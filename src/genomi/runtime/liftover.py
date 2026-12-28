"""GRCh37 <-> GRCh38 coordinate lift-over.

Wraps the pure-Python ``pyliftover`` package so any Genomi capability that needs
to translate coordinates between human genome builds can do so without
reimplementing UCSC chain-file parsing. The wrapper is the canonical entry
point — capabilities should not import ``pyliftover`` directly.

Inputs and outputs are 1-based VCF-style coordinates; ``pyliftover`` works in
0-based BED coordinates under the hood, and this module translates at the
boundary.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib
import io
import zlib
from dataclasses import dataclass, field
from functools import lru_cache
from numbers import Integral
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..coordinates import chromosome_key
from .chain_index import ChainIndex

_BUILD_ALIASES: dict[str, str] = {
    "grch37": "GRCh37",
    "hg19": "GRCh37",
    "37": "GRCh37",
    "b37": "GRCh37",
    "grch38": "GRCh38",
    "hg38": "GRCh38",
    "38": "GRCh38",
    "b38": "GRCh38",
}

_UCSC_BUILD = {"GRCh37": "hg19", "GRCh38": "hg38"}

CHAIN_FILES: dict[tuple[str, str], str] = {
    ("GRCh38", "GRCh37"): "hg38ToHg19.over.chain.gz",
    ("GRCh37", "GRCh38"): "hg19ToHg38.over.chain.gz",
}
# Chain-file source URLs live in the central registry ("liftover-chains").
LIFTOVER_CHAIN_LIBRARY = "liftover-chains"
PYLIFTOVER_REQUIREMENT = "pyliftover>=0.4"
PYLIFTOVER_INSTALL_COMMAND = f"python3 -m pip install '{PYLIFTOVER_REQUIREMENT}'"


class LiftoverConfigurationError(RuntimeError):
    """Raised when a required chain file is missing or pyliftover is unusable."""


def liftover_resources_dir(root: str | Path | None = None) -> Path:
    from .paths import genomi_data_root

    return genomi_data_root(root) / "resources" / "liftover"


def chain_file_path(
    source_build: str,
    target_build: str,
    *,
    root: str | Path | None = None,
) -> Path:
    src, tgt = normalize_build(source_build), normalize_build(target_build)
    try:
        filename = CHAIN_FILES[(src, tgt)]
    except KeyError as exc:
        raise LiftoverConfigurationError(
            f"no chain file registered for {src} -> {tgt}"
        ) from exc
    return liftover_resources_dir(root) / filename


def build_spellings(value: str) -> tuple[str, ...]:
    """Equivalent stored build labels. Preserve unknown local assemblies exactly."""
    canonical = _BUILD_ALIASES.get((value or "").strip().lower())
    if canonical is None:
        return (value,)
    return tuple(dict.fromkeys((canonical, value, *(key for key, name in _BUILD_ALIASES.items() if name == canonical))))


def normalize_build(value: str) -> str:
    key = (value or "").strip().lower()
    try:
        return _BUILD_ALIASES[key]
    except KeyError as exc:
        raise ValueError(
            f"unsupported genome build for liftover: {value!r} "
            f"(expected one of GRCh37/hg19, GRCh38/hg38)"
        ) from exc


def liftover_preflight(
    source_build: str,
    target_build: str,
    *,
    root: str | Path | None = None,
    operation: str = "liftover.preflight",
    intent: str | None = None,
    genome_build: str | None = None,
) -> dict[str, Any]:
    """Return the single setup-readiness contract for coordinate liftover.

    Liftover needs two independent resources: UCSC chain data on disk and the
    Python ``pyliftover`` dependency that parses those chains. Callers should
    use this preflight instead of checking only the library registry.
    """

    src, tgt = normalize_build(source_build), normalize_build(target_build)
    setup_intent = intent or f"lifting coordinates from {src} to {tgt}"
    if src == tgt:
        return {
            "status": "not_required",
            "tool_will_work": True,
            "operation": operation,
            "intent": setup_intent,
            "genome_build": genome_build,
            "liftover_setup": {
                "source_build": src,
                "target_build": tgt,
                "required": False,
                "reason": "same_build",
            },
        }

    from .libraries import manager as library_manager

    chain_path = chain_file_path(src, tgt, root=root)
    chain_status = library_manager.status(LIFTOVER_CHAIN_LIBRARY, root=root)
    package_status = _pyliftover_status()
    setup = {
        "source_build": src,
        "target_build": tgt,
        "required": True,
        "chain_file": {"path": str(chain_path), "exists": chain_path.is_file()},
        "chain_library": chain_status,
        "python_dependency": package_status,
    }
    if not chain_path.is_file():
        request = library_manager.missing_request(
            LIFTOVER_CHAIN_LIBRARY,
            intent=setup_intent,
            operation=operation,
            genome_build=genome_build,
            root=root,
        )
        request["reason"] = "missing_liftover_chain"
        request["liftover_setup"] = setup
        return request
    if not package_status["installed"]:
        request = _missing_pyliftover_request(
            package_status,
            operation=operation,
            intent=setup_intent,
            genome_build=genome_build,
        )
        request["reason"] = "missing_python_dependency"
        request["liftover_setup"] = setup
        return request
    return {
        "status": "available",
        "tool_will_work": True,
        "operation": operation,
        "intent": setup_intent,
        "genome_build": genome_build,
        "liftover_setup": setup,
    }


def _pyliftover_status() -> dict[str, Any]:
    error: str | None = None
    try:
        module = importlib.import_module("pyliftover")
        getattr(module, "LiftOver")
        installed = True
    except Exception as exc:
        installed = False
        error = str(exc)
    status = {
        "library": "pyliftover",
        "title": "pyliftover Python package",
        "kind": "python_package",
        "size_class": "small",
        "manual_source_required": False,
        "install_libraries": ["pyliftover"],
        "install_command": PYLIFTOVER_INSTALL_COMMAND,
        "helps": "parses UCSC liftOver chain files and performs local GRCh37/GRCh38 coordinate translation",
        "installed": installed,
        "status": "installed" if installed else "not_installed",
        "required_paths": [],
        "existing_paths": [],
        "missing_paths": [],
        "requirement": PYLIFTOVER_REQUIREMENT,
    }
    if error:
        status["error"] = error
    return status


def _missing_pyliftover_request(
    status: Mapping[str, Any],
    *,
    operation: str,
    intent: str,
    genome_build: str | None,
) -> dict[str, Any]:
    return {
        "status": "requires_library_install",
        "tool_will_work": False,
        "operation": operation,
        "intent": intent,
        "genome_build": genome_build,
        "missing_library": status,
        "how_it_helps": (
            f"For this intent ({intent}), pyliftover {status['helps']}."
        ),
        "ask_user": {
            "question": "The pyliftover Python package is not importable. Install it so Genomi can use UCSC chain files for this request?",
            "install_command": status["install_command"],
            "decline_effect": "The tool should skip liftover-dependent evidence and avoid interpreting setup gaps as negative evidence.",
        },
    }


def _preflight_error_message(preflight: Mapping[str, Any]) -> str:
    reason = str(preflight.get("reason") or preflight.get("status") or "unavailable")
    missing = preflight.get("missing_library")
    if isinstance(missing, Mapping):
        command = missing.get("install_command")
        title = missing.get("title") or missing.get("library")
        if command:
            return f"liftover setup unavailable ({reason}): {title}. Install with: {command}"
        return f"liftover setup unavailable ({reason}): {title}"
    return f"liftover setup unavailable ({reason})"


@dataclass(frozen=True)
class LiftRecordResult:
    lifted: list[dict[str, Any]]
    dropped: list[dict[str, Any]]


def _coordinate_integer(value: object, *, from_table: bool = False) -> int | None:
    """Accept decimal text from tables without truncating numeric coordinates."""
    if from_table and isinstance(value, str):
        value = value.strip()
        if not value.isascii() or not value.isdecimal():
            return None
        try:
            value = int(value)
        except ValueError:  # Exceeds Python's decimal conversion limit.
            return None
    if type(value) is not int:
        if isinstance(value, bool) or not isinstance(value, Integral):
            return None
        value = int(value)
    return value if value > 0 else None


def _distinct_builds(source_build: str, target_build: str) -> tuple[str, str]:
    source, target = normalize_build(source_build), normalize_build(target_build)
    if source == target:
        raise ValueError("source_build and target_build are identical; no liftover needed")
    return source, target


def _load_chain(path: Path) -> tuple[ChainIndex, str]:
    """Parse and digest the same compressed bytes without file discovery."""
    data = path.read_bytes()
    try:
        compressed = gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb")
        with io.BufferedReader(compressed, buffer_size=128 * 1024) as stream:
            lifter = ChainIndex(stream)
    except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
        raise LiftoverConfigurationError(f"Invalid gzip data in {path.name}.") from exc
    except ValueError as exc:
        raise LiftoverConfigurationError(str(exc)) from exc
    except ImportError as exc:  # pragma: no cover - declared as a hard dep
        raise LiftoverConfigurationError(
            _preflight_error_message(
                {
                    "reason": "missing_python_dependency",
                    "missing_library": _pyliftover_status(),
                }
            )
        ) from exc
    if not lifter.sources:
        raise LiftoverConfigurationError(f"No alignments in {path.name}")
    return lifter, hashlib.sha256(data).hexdigest()


def _chain_contigs(build: str, other: str, *sources: Mapping[str, int]) -> dict[str, int]:
    """Validate direction and reconcile one assembly's contigs across maps."""
    from .primary_sequences import PRIMARY

    names: dict[str, str] = {}
    lengths: dict[str, int] = {}

    for declarations in sources:
        for name, size in declarations.items():
            key = chromosome_key(name)
            if names.setdefault(key, name) != name:
                raise LiftoverConfigurationError(f"Multiple chain contig aliases for {name}.")
            if lengths.setdefault(key, size) != size:
                raise LiftoverConfigurationError(f"Conflicting chain lengths for {name}.")

    # A pair with exchanged filenames can still round-trip exactly. A known
    # opposite assembly length is positive evidence of a direction error.
    for key, size in lengths.items():
        if key not in PRIMARY[build]:
            continue
        expected = PRIMARY[build][key][0]
        if key == "MT" and build == "GRCh37" and size == 16571:
            continue  # UCSC hg19 uses the older mitochondrial sequence.
        if size > expected or (size != expected and size == PRIMARY[other][key][0]):
            raise LiftoverConfigurationError(f"Chain length for {names[key]} contradicts {build}.")
    return lengths


@dataclass(frozen=True, eq=False, init=False, slots=True, weakref_slot=True)
class LocalChainPair:
    """Reciprocal SNV coordinates using both UCSC chains in an authorized directory.

    The pair is an in-memory snapshot. The two SHA-256 values identify the
    compressed files in forward and return order. Construct a new pair to
    pick up changed files. Verify the direction of the supplied UCSC files.

    pair = LocalChainPair("chains", "GRCh37", "GRCh38")
    hit = pair.map_position("1", 120001)
    # For repeated joins, pass the same pair to GenotypePanel.align
    # as snv_chains=pair, with the GRCh37 panel first.
    """

    source_build: str
    target_build: str
    chain_sha256: tuple[str, str]
    _forward: ChainIndex = field(repr=False)
    _reverse: ChainIndex = field(repr=False)
    _lengths: dict[str, dict[str, int]] = field(repr=False)

    def __init__(self, directory: str | Path, source_build: str, target_build: str) -> None:
        src, tgt = _distinct_builds(source_build, target_build)
        if not directory:
            raise ValueError("An explicit chain directory is required.")
        directory = Path(directory)
        forward, forward_digest = _load_chain(directory / CHAIN_FILES[src, tgt])
        reverse, reverse_digest = _load_chain(directory / CHAIN_FILES[tgt, src])
        lengths = {
            src: _chain_contigs(src, tgt, forward.sources, reverse.targets),
            tgt: _chain_contigs(tgt, src, reverse.sources, forward.targets),
        }
        object.__setattr__(self, "source_build", src)
        object.__setattr__(self, "target_build", tgt)
        object.__setattr__(self, "chain_sha256", (forward_digest, reverse_digest))
        object.__setattr__(self, "_forward", forward)
        object.__setattr__(self, "_reverse", reverse)
        object.__setattr__(self, "_lengths", lengths)

    def contig_length(self, build: str, chrom: str) -> int | None:
        """Return the length declared by the chains, if this contig is present."""
        return self._lengths[normalize_build(build)].get(chromosome_key(chrom))

    def map_position(self, chrom: str, pos: int) -> tuple[str, int, str] | None:
        """Return (target contig, 1-based position, strand) or None.

        Require an integer source position and one exact reciprocal mapping.
        Check the returned contig. Individual points can change chromosomes.
        This does not align allele strings or check a reference sequence.
        """
        pos = _coordinate_integer(pos)
        if pos is None or not isinstance(chrom, str) or not (chrom := chrom.strip()):
            return None
        source = self._forward.source_name("MT" if chrom == "mt" else chrom)
        if source is None:
            return None
        hit = self._forward.unique(source, pos - 1)
        if hit is None:
            return None
        target, start, strand = hit
        if self._reverse.unique(target, start) != (source, pos - 1, strand):
            return None
        return _strip_chr_prefix_like(chrom, target), start + 1, strand


class LiftOver:
    """Translate coordinates from ``source_build`` to ``target_build``.

    Instances are cheap to keep around — chain parsing happens once at
    construction (a few hundred ms) and lookups are then in-memory.
    """

    def __init__(
        self,
        source_build: str,
        target_build: str,
        *,
        root: str | Path | None = None,
    ) -> None:
        self.source_build, self.target_build = _distinct_builds(source_build, target_build)
        preflight = liftover_preflight(self.source_build, self.target_build, root=root)
        if preflight.get("status") != "available":
            raise LiftoverConfigurationError(_preflight_error_message(preflight))
        self._chain_path = chain_file_path(self.source_build, self.target_build, root=root)
        self._lifter, self.chain_sha256 = _load_chain(self._chain_path)
        _chain_contigs(self.source_build, self.target_build, self._lifter.sources)
        _chain_contigs(self.target_build, self.source_build, self._lifter.targets)

    def require_inverse(self, reverse: LiftOver) -> None:
        """Reject inconsistent declarations before checking reciprocal placements."""
        src, tgt = self.source_build, self.target_build
        if (reverse.source_build, reverse.target_build) != (tgt, src):
            raise LiftoverConfigurationError("Expected the inverse chain direction.")
        _chain_contigs(src, tgt, self._lifter.sources, reverse._lifter.targets)
        _chain_contigs(tgt, src, reverse._lifter.sources, self._lifter.targets)

    @property
    def chain_path(self) -> Path:
        return self._chain_path

    def lift_position(self, chrom: str, pos: int) -> tuple[str, int] | None:
        """Lift a single 1-based VCF position.

        Returns ``None`` if the position lacks a unique alignment or maps to the
        negative strand (SNP-only callers should treat strand-flipped hits as
        unmappable; callers that need strand-aware behavior should use
        :meth:`lift_position_full`).
        """

        full = self.lift_position_full(chrom, pos)
        if full is None:
            return None
        target_chrom, target_pos, strand = full
        if strand != "+":
            return None
        return target_chrom, target_pos

    def lift_position_full(
        self, chrom: str, pos: int
    ) -> tuple[str, int, str] | None:
        """Lift a single position and return ``(chrom, pos, strand)`` or None.

        A higher chain score cannot resolve competing alignments.
        """

        return self.lift_span(chrom, pos, 1)

    def lift_span(self, chrom: str, pos: int, length: int) -> tuple[str, int, str] | None:
        """Map a 1-based span to its leftmost target position and strand.

        Require a single aligned base at every position, in order on one
        contig and strand. Matching endpoints alone can hide internal gaps.
        The result says nothing about the target reference sequence.
        """
        pos, length = _coordinate_integer(pos), _coordinate_integer(length)
        if pos is None or length is None:
            return None
        if not isinstance(chrom, str) or not (chrom := chrom.strip()):
            return None
        source = self._lifter.source_name("MT" if chrom == "mt" else chrom)
        if source is None:
            return None
        hit = self._lifter.unique(source, pos - 1)
        if hit is None:
            return None
        target, start, strand = hit
        step = 1 if strand == "+" else -1
        for offset in range(1, length):
            hit = self._lifter.unique(source, pos - 1 + offset)
            if hit != (target, start + step * offset, strand):
                return None
        left = start if strand == "+" else start - length + 1
        return _strip_chr_prefix_like(chrom, target), left + 1, strand

    def lift_records(
        self,
        records: Iterable[Mapping[str, Any]],
        *,
        chrom_field: str = "chrom",
        pos_field: str = "pos",
    ) -> LiftRecordResult:
        """Lift a stream of row-shaped records.

        Each record is shallow-copied with ``chrom_field`` and ``pos_field``
        replaced. Records that fail to lift are returned in ``dropped`` with a
        ``"liftover_reason"`` field for missing coordinates, invalid positions,
        non-unique or absent alignments (``"unmapped"``), or strand flips.
        """

        lifted: list[dict[str, Any]] = []
        dropped: list[dict[str, Any]] = []
        for record in records:
            chrom = record.get(chrom_field)
            pos_raw = record.get(pos_field)
            if chrom is None or pos_raw is None:
                dropped.append({**dict(record), "liftover_reason": "missing_coordinates"})
                continue
            pos = _coordinate_integer(pos_raw, from_table=True)
            if pos is None:
                dropped.append({**dict(record), "liftover_reason": "invalid_position"})
                continue
            full = self.lift_position_full(chrom, pos)
            if full is None:
                dropped.append({**dict(record), "liftover_reason": "unmapped"})
                continue
            target_chrom, target_pos, strand = full
            if strand != "+":
                dropped.append(
                    {**dict(record), "liftover_reason": "strand_flipped"}
                )
                continue
            new_record = dict(record)
            new_record[chrom_field] = target_chrom
            new_record[pos_field] = target_pos
            lifted.append(new_record)
        return LiftRecordResult(lifted=lifted, dropped=dropped)


@lru_cache(maxsize=8)
def _cached_map(source: str, target: str, root: Path, digest: str) -> LiftOver:
    lifter = LiftOver(source, target, root=root)
    if lifter.chain_sha256 != digest:
        raise LiftoverConfigurationError("Chain file changed while loading. Retry liftover.")
    return lifter


def get_liftover(
    source_build: str,
    target_build: str,
    *,
    root: str | Path | None = None,
) -> LiftOver:
    """Reuse a parsed map only for the same resource location and chain bytes."""
    from .file_digests import content_sha256
    from .libraries.transforms import sha256_file
    from .paths import genomi_data_root

    location = genomi_data_root(root).resolve()
    if normalize_build(source_build) == normalize_build(target_build):
        raise ValueError("source_build and target_build are identical; no liftover needed")
    path = chain_file_path(source_build, target_build, root=location)
    if not path.is_file():
        # Preserve the actionable missing-library error from preflight.
        return LiftOver(source_build, target_build, root=location)
    digest = content_sha256(
        path, "liftover-chain", lambda current, _: sha256_file(current), fresh_read=sha256_file,
    )
    return _cached_map(source_build, target_build, location, digest)


get_liftover.cache_clear = _cached_map.cache_clear


def _strip_chr_prefix_like(input_chrom: str, output_chrom: str) -> str:
    """Apply the caller's contig style without collapsing a repeated prefix."""
    key = chromosome_key(output_chrom)
    if key.startswith("chr"):
        return output_chrom
    if key == "MT":
        if input_chrom.startswith("chr"):
            return "chrMT" if input_chrom == "chrMT" else "chrM"
        return "MT" if input_chrom in {"MT", "mt"} else "M"
    return f"chr{key}" if input_chrom.startswith("chr") else key
