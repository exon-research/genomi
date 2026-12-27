"""Select one PharmCAT result set before reading or combining its contents."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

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

FileState = tuple[int, int, int, int, int]


def classify(name: str) -> tuple[str, str] | None:
    for suffix, kind in _SUFFIXES.items():
        if name.lower().endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)], kind
    return None


def _files(folder: Path, base: str | None) -> Iterator[tuple[Path, str, str]]:
    for path in folder.rglob("*"):
        spec = classify(path.name)
        if spec and (base is None or base == spec[0]) and not path.is_symlink() and path.is_file():
            yield path, *spec


def _state(path: Path) -> FileState:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def snapshot(folder: Path, base: str) -> dict[Path, FileState]:
    return {p: _state(p) for p, _, _ in _files(folder, base)}


def select_files(
    folder: Path, base: str | None, *, limit: int, previous: dict[Path, FileState] | None = None
) -> tuple[list[Path], str | None]:
    selected: dict[str, Path] = {}
    group = None
    for path, stem, kind in _files(folder, base):
        if previous and previous.get(path) == _state(path):
            continue
        key = (path.parent, stem)
        if (group and group != key) or kind in selected or len(selected) >= limit:
            return [], "ambiguous_pharmcat_artifacts"
        group = key
        selected[kind] = path
    return sorted(selected.values()), None


def conflict(artifacts: JsonObject) -> str | None:
    """Explicit inputs may be renamed. Validate the identity fields the caller supplies."""
    metadata = [
        (artifacts.get(key) or {}).get("metadata") or {}
        for key in ("named_allele_match_json", "phenotype_json", "report_json")
    ]
    samples = {str(m["sample_id"]).strip() for m in metadata if m.get("sample_id") is not None}
    if len(samples - {""}) > 1:
        return "conflicting_pharmcat_samples"
    builds = {str(m["genome_build"]).strip().casefold() for m in metadata if m.get("genome_build")}
    if len(builds) > 1:
        return "conflicting_pharmcat_builds"
    return None
