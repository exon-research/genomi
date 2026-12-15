"""Publication and verification of private ClinVar match artifacts."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Any, TextIO

from ...runtime.external import file_metadata, matching_manifest, read_manifest, utc_now
from ...runtime.file_digests import content_sha256, fingerprint
from ...runtime.libraries import manager
from ...runtime.libraries.transforms import file_lock, sha256_file
from ...runtime.private_storage import atomic_private_text_writer, atomic_write_private_json, refuse_symlink
from . import clinvar_binding
from .constants import SHARED_EVIDENCE_ALIAS

Record = dict[str, Any]


def output_lock(output: Path) -> file_lock:
    return file_lock(Path(f"{output}.genomi-clinvar.lock"))


def require_separate_output(output: Path, *inputs: Path | None) -> None:
    """Protect both the input and its manifest from an overlapping destination."""
    protected = {item.resolve() for item in inputs if item is not None}
    for target in (output, Path(f"{output}.genomi-manifest.json"), output_lock(output).path):
        refuse_symlink(target)
        if target.resolve() in protected:
            raise ValueError("ClinVar output must be separate from the evidence inputs.")


def require_output_outside_store(output: Path, connection: sqlite3.Connection) -> None:
    """Protect attached stores and any pinned index not needed by a population-only read."""
    databases = {name: Path(path) for _, name, path in connection.execute("pragma database_list") if path}
    protected = set(databases.values())
    for schema in ("main", SHARED_EVIDENCE_ALIAS):
        if schema in databases and (binding := clinvar_binding.binding_for(connection, schema)):
            protected.add(manager.clinvar_index_path(binding["build"], binding["sha256"]))
    paths = [Path(f"{path}{suffix}") for path in protected for suffix in ("", "-wal", "-shm", "-journal")]
    require_separate_output(output, *paths)


def match_checksum(path: Path, sample_input_id: str | None) -> str:
    return content_sha256(path, ("clinvar-matches", sample_input_id), lambda current, _: sha256_file(current))


def _matches_output(path: Path, manifest: Record) -> bool:
    return (
        manifest.get("output_metadata") == file_metadata(path)
        and manifest.get("output_sha256") == match_checksum(path, manifest["sample_input_id"])
    )


def match_manifest(matches: Path) -> Record:
    manifest = read_manifest(f"{matches}.genomi-manifest.json")
    if not isinstance(manifest, dict):
        return {}
    if manifest.get("sample_input_id") and not _matches_output(matches, manifest):
        raise ValueError("ClinVar match provenance does not match the supplied records.")
    return manifest


def cached_matches(output: Path, expected: Record) -> Record | None:
    cached = matching_manifest(f"{output}.genomi-manifest.json", expected, required_paths=[output])
    if cached and isinstance(cached.get("stats"), dict) and _matches_output(output, cached):
        return cached
    return None


@contextmanager
def match_writer(
    output: Path, sample: Path, expected: Record,
) -> Iterator[tuple[TextIO, Record]]:
    """Serialize writers so a manifest always commits the bytes from its own sample."""
    stats: Record = {}
    before = fingerprint(sample.resolve(strict=True))
    with output_lock(output):
        with atomic_private_text_writer(output) as handle:
            yield handle, stats
            if fingerprint(sample.resolve(strict=True)) != before:
                raise RuntimeError("Sample changed during ClinVar matching.")
        atomic_write_private_json(f"{output}.genomi-manifest.json", {
            **expected,
            "created_at_utc": utc_now(),
            "output_metadata": file_metadata(output),
            "output_sha256": match_checksum(output, expected["sample_input_id"]),
            "stats": stats,
        })
