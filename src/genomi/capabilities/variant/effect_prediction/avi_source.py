"""Local reader and fast matcher for AlphaGenome Variant Impact (AVI) TSV/BGZF files.

Supports the official Ensembl/DeepMind 6-column AVI format:
``chrom<TAB>pos<TAB>ref<TAB>alt<TAB>raw_score<TAB>phred``
with optional ``#`` comment or header lines, in plain TSV, gzip/BGZF, or
Tabix-indexed BGZF (``.tbi`` / ``.csi``).
"""

from __future__ import annotations

import gzip
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Iterator

try:
    from isal import igzip as _fast_gzip
except ImportError:  # pragma: no cover - optional acceleration
    _fast_gzip = None

try:
    import pysam
except ImportError:  # pragma: no cover - pysam is a core dependency
    pysam = None  # type: ignore[assignment]

from ....active_genome_index.snv_observations import NUCLEAR_CONTIG_SET, canonical_nuclear_chrom
from ....runtime.external import read_manifest
from .models import ALPHAGENOME_AVI_LIBRARY

JsonObject = dict[str, Any]

_SMALL_FILE_SHA256_LIMIT = 64 * 1024 * 1024  # 64 MiB
_SAMPLE_BYTES = 65536

_CHROM_BYTES_TO_CANONICAL: dict[bytes, str] = {}
for _contig in sorted(NUCLEAR_CONTIG_SET):
    _short = _contig[3:]
    for _variant in (_contig, _contig.upper(), _contig.lower(), _short, _short.lower()):
        _CHROM_BYTES_TO_CANONICAL[_variant.encode("ascii")] = _contig


@dataclass(frozen=True)
class AviScore:
    """One precomputed AlphaGenome AVI score record."""

    chrom: str
    pos: int
    ref: str
    alt: str
    raw_score: float
    phred: float


@dataclass
class ChromosomeMatchResult:
    """Matched scores and explicit audit counters for one chromosome."""

    chrom: str
    scores: dict[tuple[int, str, str], AviScore]
    reference_mismatch_alleles: int = 0
    unmatched_in_scope_alleles: int = 0


def has_tabix_index(avi_path: Path) -> bool:
    return any(avi_path.with_name(avi_path.name + suffix).is_file() for suffix in (".tbi", ".csi"))


def avi_source_identity(avi_path: str | Path) -> JsonObject:
    """Return release, retrieval time, and a fast deterministic source fingerprint."""
    path = Path(avi_path)
    resolved = path.resolve(strict=True)
    stat_info = resolved.stat()
    manifest_path = path.with_name(path.name + ".genomi-manifest.json")
    manifest = read_manifest(manifest_path) or {}
    fingerprint = _fast_file_fingerprint(resolved, stat_info.st_size, stat_info.st_mtime_ns)
    version = str(manifest.get("version") or "").strip() or f"local-{fingerprint[:12]}"
    return {
        "library": ALPHAGENOME_AVI_LIBRARY,
        "version": version,
        "retrieved_at": manifest.get("downloaded_at_utc"),
        "source_fingerprint": fingerprint,
        "size_bytes": stat_info.st_size,
        "mtime_ns": stat_info.st_mtime_ns,
        "tabix_indexed": has_tabix_index(path),
    }


def _fast_file_fingerprint(path: Path, size_bytes: int, mtime_ns: int) -> str:
    digest = hashlib.sha256()
    if size_bytes <= _SMALL_FILE_SHA256_LIMIT:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return f"sha256:{digest.hexdigest()}"
    digest.update(f"size:{size_bytes}:mtime:{mtime_ns}:".encode("ascii"))
    with path.open("rb") as handle:
        digest.update(handle.read(_SAMPLE_BYTES))
        if size_bytes > _SAMPLE_BYTES:
            handle.seek(max(0, size_bytes - _SAMPLE_BYTES))
            digest.update(handle.read(_SAMPLE_BYTES))
    return f"sampled-sha256:{digest.hexdigest()}"


def _is_gzip(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(2) == b"\x1f\x8b"


def _open_binary_stream(path: Path) -> BinaryIO:
    if _is_gzip(path):
        if pysam is not None:
            try:
                return pysam.BGZFile(str(path), "rb")  # type: ignore[return-value]
            except OSError:
                pass
        if _fast_gzip is not None:
            return _fast_gzip.open(path, "rb")  # type: ignore[return-value]
        return gzip.open(path, "rb")  # type: ignore[return-value]
    return path.open("rb")


_STREAM_CHUNK_BYTES = 4 * 1024 * 1024  # 4 MiB chunked decompression


def _iter_binary_lines(handle: BinaryIO) -> Iterator[bytes]:
    """Read binary lines in 4 MiB chunks for high-throughput BGZF/gzip scanning."""
    remainder = b""
    while True:
        chunk = handle.read(_STREAM_CHUNK_BYTES)
        if not chunk:
            break
        data = remainder + chunk
        last_nl = data.rfind(b"\n")
        if last_nl == -1:
            remainder = data
            continue
        remainder = data[last_nl + 1 :]
        yield from data[:last_nl].split(b"\n")
    if remainder:
        yield remainder


def _tabix_contig_map(tbx: Any) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for contig in tbx.contigs:
        canonical = canonical_nuclear_chrom(contig)
        if canonical and canonical not in mapping:
            mapping[canonical] = contig
    return mapping


def _parse_avi_bytes_line(line: bytes, expected_chrom: str | None = None) -> tuple[str, int, str, str, float, float] | None:
    stripped = line.strip()
    if not stripped or stripped[0:1] == b"#":
        return None
    parts = stripped.split(b"\t")
    if len(parts) < 6:
        return None
    if expected_chrom is None:
        chrom = _CHROM_BYTES_TO_CANONICAL.get(parts[0])
        if chrom is None:
            return None
    else:
        chrom = expected_chrom
    try:
        pos = int(parts[1])
        raw_score = float(parts[4])
        phred = float(parts[5])
    except ValueError:
        return None
    ref = parts[2].decode("ascii", errors="ignore").upper()
    alt = parts[3].decode("ascii", errors="ignore").upper()
    if len(ref) != 1 or len(alt) != 1:
        return None
    return (chrom, pos, ref, alt, raw_score, phred)


def _parse_avi_text_line(line: str, canonical_chrom: str) -> tuple[int, str, str, float, float] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    parts = stripped.split("\t")
    if len(parts) < 6:
        return None
    try:
        pos = int(parts[1])
        raw_score = float(parts[4])
        phred = float(parts[5])
    except ValueError:
        return None
    ref = parts[2].upper()
    alt = parts[3].upper()
    if len(ref) != 1 or len(alt) != 1:
        return None
    return (pos, ref, alt, raw_score, phred)


def match_chromosome_tabix(
    avi_path: Path,
    chrom: str,
    target_alleles: set[tuple[int, str, str]],
    *,
    start_pos: int | None = None,
    end_pos: int | None = None,
) -> ChromosomeMatchResult:
    """Stream one chromosome (or genomic sub-range) from a Tabix-indexed BGZF AVI file."""
    if not target_alleles:
        return ChromosomeMatchResult(chrom=chrom, scores={})
    if pysam is None:  # pragma: no cover
        raise RuntimeError("pysam is required for Tabix-indexed AVI reading")

    positions = {pos for pos, _ref, _alt in target_alleles}
    matched: dict[tuple[int, str, str], AviScore] = {}
    avi_ref_by_pos: dict[int, str] = {}

    with pysam.TabixFile(str(avi_path)) as tbx:
        contig_map = _tabix_contig_map(tbx)
        contig = contig_map.get(chrom)
        if contig is None:
            return ChromosomeMatchResult(
                chrom=chrom,
                scores={},
                unmatched_in_scope_alleles=len(target_alleles),
            )
        min_pos = max(min(positions), start_pos) if start_pos is not None else min(positions)
        max_pos = min(max(positions), end_pos) if end_pos is not None else max(positions)
        if min_pos > max_pos:
            return ChromosomeMatchResult(chrom=chrom, scores={})
        # For sparse small sets, targeted point queries beat scanning an entire chromosome.
        if len(positions) <= 500:
            for pos in sorted(positions):
                if pos < min_pos or pos > max_pos:
                    continue
                for raw_line in tbx.fetch(contig, pos - 1, pos):
                    parsed = _parse_avi_text_line(raw_line, chrom)
                    if parsed is None or parsed[0] != pos:
                        continue
                    _record_hit(chrom, parsed, target_alleles, matched, avi_ref_by_pos)
        else:
            pos_str_set = {str(pos) for pos in positions}
            for raw_line in tbx.fetch(contig, min_pos - 1, max_pos):
                parts = raw_line.split("\t", 2)
                if len(parts) < 3 or parts[1] not in pos_str_set:
                    continue
                parsed = _parse_avi_text_line(raw_line, chrom)
                if parsed is None:
                    continue
                _record_hit(chrom, parsed, target_alleles, matched, avi_ref_by_pos)

    return _finalize_chrom_result(chrom, target_alleles, matched, avi_ref_by_pos)


def match_all_chromosomes_streaming(
    avi_path: Path,
    targets_by_chrom: dict[str, set[tuple[int, str, str]]],
) -> Iterator[ChromosomeMatchResult]:
    """Single-pass chunked byte-filtered stream over a plain or gzipped AVI file without Tabix."""
    if not targets_by_chrom:
        return

    pos_bytes_by_chrom: dict[str, set[bytes]] = {
        chrom: {str(pos).encode("ascii") for pos, _ref, _alt in alleles}
        for chrom, alleles in targets_by_chrom.items()
        if alleles
    }
    matched_by_chrom: dict[str, dict[tuple[int, str, str], AviScore]] = {
        chrom: {} for chrom in pos_bytes_by_chrom
    }
    avi_ref_by_chrom: dict[str, dict[int, str]] = {
        chrom: {} for chrom in pos_bytes_by_chrom
    }

    with _open_binary_stream(avi_path) as handle:
        for line in _iter_binary_lines(handle):
            if not line or line[0:1] == b"#":
                continue
            parts = line.split(b"\t", 2)
            if len(parts) < 3:
                continue
            chrom = _CHROM_BYTES_TO_CANONICAL.get(parts[0])
            if chrom is None:
                continue
            pos_set = pos_bytes_by_chrom.get(chrom)
            if not pos_set or parts[1] not in pos_set:
                continue
            parsed = _parse_avi_bytes_line(line, expected_chrom=chrom)
            if parsed is None:
                continue
            _chrom, pos, ref, alt, raw_score, phred = parsed
            _record_hit(
                chrom,
                (pos, ref, alt, raw_score, phred),
                targets_by_chrom[chrom],
                matched_by_chrom[chrom],
                avi_ref_by_chrom[chrom],
            )

    for chrom, alleles in targets_by_chrom.items():
        if not alleles:
            continue
        yield _finalize_chrom_result(
            chrom,
            alleles,
            matched_by_chrom[chrom],
            avi_ref_by_chrom[chrom],
        )


def lookup_avi_alleles(
    avi_path: Path,
    alleles: list[tuple[str, int, str, str]],
) -> dict[tuple[str, int, str, str], AviScore]:
    """Point lookup for small public/target SNV batches (Tabix when indexed, else stream)."""
    by_chrom: dict[str, set[tuple[int, str, str]]] = {}
    for chrom, pos, ref, alt in alleles:
        canonical = canonical_nuclear_chrom(chrom)
        ref_u = ref.upper()
        alt_u = alt.upper()
        if canonical and len(ref_u) == 1 and len(alt_u) == 1 and ref_u != alt_u:
            by_chrom.setdefault(canonical, set()).add((int(pos), ref_u, alt_u))
    if not by_chrom:
        return {}

    found: dict[tuple[str, int, str, str], AviScore] = {}
    if has_tabix_index(avi_path) and pysam is not None:
        for chrom, targets in by_chrom.items():
            res = match_chromosome_tabix(avi_path, chrom, targets)
            for (pos, ref, alt), score in res.scores.items():
                found[(chrom, pos, ref, alt)] = score
    else:
        for res in match_all_chromosomes_streaming(avi_path, by_chrom):
            for (pos, ref, alt), score in res.scores.items():
                found[(res.chrom, pos, ref, alt)] = score
    return found


def _record_hit(
    chrom: str,
    parsed: tuple[int, str, str, float, float],
    target_alleles: set[tuple[int, str, str]],
    matched: dict[tuple[int, str, str], AviScore],
    avi_ref_by_pos: dict[int, str],
) -> None:
    pos, ref, alt, raw_score, phred = parsed
    if pos not in avi_ref_by_pos:
        avi_ref_by_pos[pos] = ref
    key = (pos, ref, alt)
    if key in target_alleles:
        matched[key] = AviScore(
            chrom=chrom,
            pos=pos,
            ref=ref,
            alt=alt,
            raw_score=raw_score,
            phred=phred,
        )


def _finalize_chrom_result(
    chrom: str,
    target_alleles: set[tuple[int, str, str]],
    matched: dict[tuple[int, str, str], AviScore],
    avi_ref_by_pos: dict[int, str],
) -> ChromosomeMatchResult:
    ref_mismatches = 0
    unmatched = 0
    for key in target_alleles:
        if key in matched:
            continue
        pos, ref, _alt = key
        avi_ref = avi_ref_by_pos.get(pos)
        if avi_ref is not None and avi_ref != ref:
            ref_mismatches += 1
        else:
            unmatched += 1
    return ChromosomeMatchResult(
        chrom=chrom,
        scores=matched,
        reference_mismatch_alleles=ref_mismatches,
        unmatched_in_scope_alleles=unmatched,
    )
