"""Select, verify and publish a single PharmCAT result set."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ....runtime.libraries.transforms import file_lock
from ....runtime.liftover import build_spellings
from ....runtime.private_storage import atomic_write_private_json, read_private_json
from ._common import JsonObject

_SUFFIXES = {
    ".report.tsv": "calls_only_tsv",
    ".report.json": "report_json",
    ".report.html": "report_html",
    ".match.json": "named_allele_match_json",
    ".phenotype.json": "phenotype_json",
    **{
        f".{stem}.vcf{extension}": kind
        for stem, kind in (
            ("missing_pgx_var", "missing_pgx_positions_vcf"),
            ("missing_pgx_positions", "missing_pgx_positions_vcf"),
            ("preprocessed", "preprocessed_vcf"),
        )
        for extension in ("", ".gz", ".bgz")
    },
}
_STAGE_PREFIX = ".genomi-pharmcat-"
_AMBIGUOUS = "ambiguous_pharmcat_artifacts"


def classify(name: str) -> tuple[str, str] | None:
    for suffix, kind in _SUFFIXES.items():
        if name.lower().endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)], kind
    return None


def _files(folder: Path, base: str | None) -> Iterator[tuple[Path, str, str]]:
    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(_STAGE_PREFIX)]
        for name in names:
            spec = classify(name)
            if spec and (base is None or base == spec[0]):
                path = Path(root) / name
                if not path.is_symlink() and path.is_file():
                    yield path, *spec


def _index(folder: Path, base: str) -> Path:
    return folder / f"{base}.genomi-pharmcat.json"


def _published(folder: Path, base: str) -> dict[str, str] | None:
    """Only Genomi runs have an index. Never follow a path from that index."""
    index = _index(folder, base)
    if not index.exists() and not index.is_symlink():
        return None
    if not index.is_file():
        raise ValueError("Invalid PharmCAT output index")
    value = read_private_json(index)
    if not isinstance(value, dict) or not value or not all(
        isinstance(digest, str) and len(digest) == 64 for digest in value.values()
    ):
        raise ValueError("Invalid PharmCAT output index")
    return value


def select_files(
    folder: Path | None, base: str | None, *, limit: int, explicit: dict[str, Path],
) -> tuple[dict[str, Path], str | None]:
    """Resolve overrides before parsing. Unmarked files may have been renamed."""
    selected = dict(explicit)
    parents = {p.parent.resolve() for p in explicit.values()}
    stems = {base} if base else set()
    for kind, path in explicit.items():
        if path.exists() and not path.is_file():
            return {}, _AMBIGUOUS
        if spec := classify(path.name):
            if spec[1] != kind:
                return {}, _AMBIGUOUS
            stems.add(spec[0])
    if len(set(p.resolve() for p in selected.values())) != len(selected):
        return {}, _AMBIGUOUS
    published = None
    group = None
    if folder is not None:
        for path, stem, kind in _files(folder, base):
            key = path.parent, stem
            if group is None:
                group = key
                parents.add(path.parent.resolve())
                stems.add(stem)
                try:
                    published = _published(*key)
                except (OSError, ValueError):
                    return {}, _AMBIGUOUS
            if group != key:
                return {}, _AMBIGUOUS
            if kind in explicit or (published is not None and path.name not in published):
                continue
            if kind in selected or len(selected) >= limit:
                return {}, _AMBIGUOUS
            selected[kind] = path
    if len(stems) > 1 or len(parents) > 1:
        return {}, _AMBIGUOUS
    if published is not None and set(published) != {p.name for p in selected.values()}:
        return {}, _AMBIGUOUS
    return selected, None


def verified(artifacts: JsonObject, *, complete: bool) -> bool:
    """The descriptor, parsed record and any published index must agree."""
    files = artifacts["files"]
    digests = {item["name"]: item["content_sha256"] for item in files}
    for value in artifacts.values():
        if isinstance(value, dict) and (source := value.get("artifact")):
            if digests.get(source["name"]) != source.get("content_sha256"):
                return False
    for item in files:
        path = Path(item["path"])
        if spec := classify(path.name):
            try:
                published = _published(path.parent, spec[0])
            except (OSError, ValueError):
                return False
            if published is None:
                continue
            if complete:
                return published == digests
            return digests.items() <= published.items()
    return True


@contextmanager
def run_directory(folder: Path, *, dry_run: bool) -> Iterator[Path]:
    """Never share an exported VCF or partially written outputs with another run."""
    if dry_run:
        yield folder
        return
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix=_STAGE_PREFIX) as stage:
        yield Path(stage)


def publish(stage: Path, folder: Path, base: str, files: list[JsonObject]) -> None:
    """Publish the chosen outputs together, preserving unrelated and omitted files."""
    outputs = {item["name"]: Path(item["path"]) for item in files}
    digests = {item["name"]: item["content_sha256"] for item in files}
    if not all(digests.values()):
        raise OSError("Unreadable PharmCAT output")
    vcf = f"{base}.pharmcat-input.vcf"
    manifest = f"{vcf}.genomi-manifest.json"
    # A wrapper may put logs and scratch files beside its reports. Publish
    # only known companions, keeping them outside the evidence digest map.
    companions = {vcf, manifest, f"{base}.match.html", f"{base}.match_warnings.txt"}
    for path in stage.iterdir():
        vcf_index = path.suffix in {".tbi", ".csi", ".idx"} and classify(path.stem) in {
            (base, "missing_pgx_positions_vcf"), (base, "preprocessed_vcf"),
        }
        if (path.name in companions or vcf_index) and path.is_file():
            outputs[path.name] = path
    if (stage / manifest).is_file():
        data = read_private_json(stage / manifest)
        data["output"]["path"] = str(folder / vcf)
        atomic_write_private_json(stage / manifest, data)
    index = _index(folder, base)
    atomic_write_private_json(stage / index.name, digests)
    # Index first. Readers overlapping publication must see one consistent set
    # of bytes, or resolve no evidence at all.
    updates = {index.name: stage / index.name, **outputs}
    backup = stage / ".previous"
    backup.mkdir()
    with file_lock(folder / f".{base}.genomi-pharmcat.lock", timeout_seconds=30, temporary=True):
        for name, path in updates.items():
            dest = folder / name
            if dest.is_symlink() or path.is_symlink() or not path.is_file():
                raise OSError("Invalid PharmCAT file")
            if dest.exists():
                os.link(dest, backup / name)
            path.chmod(0o600)
        replaced = []
        try:
            for name, path in updates.items():
                path.replace(folder / name)
                replaced.append(name)
        except OSError:
            for name in reversed(replaced):
                if (backup / name).exists():
                    (backup / name).replace(folder / name)
                else:
                    (folder / name).unlink()
            raise


def conflict(
    artifacts: JsonObject, *, sample: str | None = None, header: JsonObject | None = None,
) -> str | None:
    """Compare the shared matcher identity, separate from the reporter timestamp."""
    metadata = [
        (artifacts.get(key) or {}).get("metadata") or {}
        for key in ("named_allele_match_json", "phenotype_json", "report_json")
    ]
    header = header or {}
    samples = {str(m["sample_id"]) for m in metadata if m.get("sample_id") not in (None, "")}
    if sample:
        samples.add(sample)
    declared = header.get("samples") or []
    if len(samples) > 1 or (len(declared) == header.get("sample_count") and not samples.issubset(declared)):
        return "conflicting_pharmcat_samples"
    builds = {str(m["genome_build"]).strip().casefold() for m in metadata if m.get("genome_build")}
    # An AGI can declare GRCh38 while the matcher names its patch level.
    reference = str(header.get("reference") or header.get("referenceInfo") or "").casefold()
    assembly = build_spellings(reference.partition(".p")[0])[0]
    if len(builds) > 1 or (assembly in {"GRCh37", "GRCh38"} and any(
        build_spellings(build.partition(".p")[0])[0] != assembly for build in builds
    )):
        return "conflicting_pharmcat_builds"
    for key in ("timestamp", "named_allele_matcher_version", "top_candidates_only", "find_combinations", "call_cyp2d"):
        values = [m.get(key) for m in metadata[:2]]
        values.append(metadata[2].get("matcher_timestamp" if key == "timestamp" else key))
        if len({str(v) for v in values if v is not None and v != ""}) > 1:
            return "conflicting_pharmcat_runs"
    return None
