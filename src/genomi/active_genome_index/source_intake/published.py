"""Use a completed plain VCF revision as its own managed parse cache.

A pending reference pass, an explicit builder and a standalone intake still
own a mutable database. Only the operation that registered a new single-pass
VCF can release that exact build, after the durable registry write.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from collections.abc import Iterator
from typing import Any

from .._agi_readiness import ActiveGenomeIndexSchemaTooNew
from .._agi_schema import SCHEMA_VERSION, _active_genome_index_build_lock, connect_existing, default_agi_path
from .._agi_build import _guard_agi_rebuild
from ..identity import read_agi_snapshot_identity
from ..revisions import immutable_agi_revision_path, verify_immutable_agi_revision
from .detection import SourceDetection, detect_source


@contextmanager
def managed_intake(source: Path) -> Iterator[SourceDetection]:
    """Serialize the canonical, build, registry pin and release for a single VCF."""
    detection = detect_source(source)
    if detection.source_format != "vcf":
        yield detection
        return
    build = default_agi_path(source)
    with _active_genome_index_build_lock(build.with_suffix(".intake")):
        yield detection


def published_cache(
    build: Path, source_digest: str, *, agi_id: str, force: bool = False, root: str | Path | None = None
) -> Path | None:
    from ...runtime import context

    if build.exists():
        return None
    run = context.load_registry(root).get("agis", {}).get(agi_id)
    if not run or run.get("agi_source_format") != "vcf" or run.get("source_content_sha256") != source_digest:
        return None
    if run.get("agi_build_path") != str(build.resolve()):
        return None
    revision = context.require_registered_agi_revision(run, root=root)
    snapshot_id = revision["agi_snapshot_id"]
    version = int(revision.get("agi_schema_version") or 0)
    if version > SCHEMA_VERSION:
        raise ActiveGenomeIndexSchemaTooNew("Upgrade Genomi before rebuilding a newer registered index.")
    path = immutable_agi_revision_path(build, snapshot_id)
    if str(path) != revision["agi_path"] or not path.is_file():
        return None
    if force:
        # Rebuild at the work path, leaving the corrupt historical file
        # untouched. Never downgrade a readable index or an unknown pin.
        try:
            _guard_agi_rebuild(path)
        except sqlite3.DatabaseError:
            if not version:
                raise
        return None
    verify_immutable_agi_revision(
        path, expected_artifact_sha256=revision["agi_artifact_sha256"], expected_snapshot_id=snapshot_id
    )
    _guard_agi_rebuild(path)
    return path


def finish_publication(source: Path, result: dict[str, Any], run: dict[str, Any]) -> None:
    """Point callers at the durable output. Leave any unrelated build alone."""
    if result.get("source_format") != "vcf" or result.get("status") != "completed":
        return
    step = result["steps"][0]["result"]
    snapshot_id = step.get("agi_snapshot_id")
    if not snapshot_id or snapshot_id != run.get("agi_snapshot_id"):
        return
    build = default_agi_path(source)
    published = immutable_agi_revision_path(build, snapshot_id)
    if str(published) != run.get("agi_path") or not published.is_file():
        return
    result["outputs"]["agi_path"] = step["agi_path"] = str(published)
    if step.get("status") != "completed" or not step.get("active_genome_index_complete"):
        return
    with _active_genome_index_build_lock(build):
        if build.is_symlink() or not build.is_file() or str(build.resolve()) != run.get("agi_build_path"):
            return
        if read_agi_snapshot_identity(build).get("agi_snapshot_id") != snapshot_id:
            return
        # Let SQLite retire its own WAL and sidecars. Another reader, or an
        # interrupted cleanup, should only cost space after a successful pin.
        try:
            with connect_existing(build) as connection:
                connection.execute("pragma busy_timeout = 0")
                if connection.execute("pragma journal_mode = delete").fetchone()[0] != "delete":
                    return
        except sqlite3.OperationalError:
            return
        if any(Path(str(build) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            return
        try:
            build.unlink(missing_ok=True)
        except PermissionError:
            return
