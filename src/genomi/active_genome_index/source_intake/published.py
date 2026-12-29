"""Reuse registered AGI snapshots and release verified managed builds."""

from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path
import sqlite3
from typing import Any

from ...runtime.paths import ACTIVE_GENOME_INDEX_DB_NAME, genomi_data_root, sample_slug_from_source
from .._agi_readiness import (
    ActiveGenomeIndexSchemaTooNew, _active_genome_index_readiness_from_connection, active_genome_index_readiness,
)
from .._agi_schema import SCHEMA_VERSION, _active_genome_index_build_lock, connect_existing, connect_existing_readonly
from .._agi_build import _guard_agi_rebuild
from ..identity import agi_snapshot_identity_from_metadata, read_agi_snapshot_identity, source_content_sha256
from ..revisions import (
    _fsync_directory, _make_read_only, immutable_agi_revision_path, verify_immutable_agi_revision,
)


def vcf_publication(build: Path):
    """Serialize managed VCF intake and its detached reference continuation."""
    return _active_genome_index_build_lock(build.with_suffix(".intake"))


def publish_staged_group(staged: Path, build: Path, snapshot_id: str) -> Path:
    """Seal a private, closed, journal-free composite without a second SQLite copy."""
    if staged.is_symlink() or staged.stat().st_nlink != 1 or _has_sidecars(staged):
        raise ValueError("combined_index_not_self_contained")
    revision = immutable_agi_revision_path(build, snapshot_id)
    revision.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _make_read_only(staged)
    # Never link a user input or a mutable cache. The enclosing temporary
    # directory owns the only other name and retires it before registration.
    os.link(staged, revision)
    _fsync_directory(revision.parent)
    return revision


def _has_sidecars(path: Path) -> bool:
    return any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))


def published_cache(
    build: Path, source_digest: str, *, agi_id: str, agi_format: str = "vcf",
    force: bool = False, root: str | Path | None = None
) -> Path | None:
    from ...runtime import context

    if build.exists():
        return None
    run = context.load_registry(root).get("agis", {}).get(agi_id)
    if not run or run.get("agi_source_format") != agi_format or run.get("source_content_sha256") != source_digest:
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


def cached_single_build(source, detection, work_dir, *, build, limit, force, reference=None, mate=None):
    """Reuse a published array, bundle or alignment only for the exact inputs."""
    from ...runtime import context

    fmt = detection.source_format
    agi_id = sample_slug_from_source(source, source_format=fmt)
    run = context.load_registry().get("agis", {}).get(agi_id)
    if (not run or run.get("genome_build") != build or run.get("agi_source_format") != fmt
            or run.get("agi_source_member") != detection.member_name):
        return None
    # A sequencing snapshot can identify the derived callset in its SQLite
    # identity. Verify both original containers and the ordered mate separately.
    mate_digest = source_content_sha256(mate) if mate else None
    if mate_digest != run.get("agi_mate_digest"):
        return None
    digests = [source_content_sha256(source)] + ([mate_digest] if mate else [])
    if sorted(digests) != run.get("agi_member_digests"):
        return None
    path = published_cache(work_dir / ACTIVE_GENOME_INDEX_DB_NAME, run["source_content_sha256"],
                           agi_id=agi_id, agi_format=fmt, force=force)
    if not path:
        return None
    with closing(connect_existing_readonly(path)) as db:
        readiness = _active_genome_index_readiness_from_connection(db)
        if fmt in ("fastq", "bam", "cram") and limit is None:
            from .. import genome_tracks
            from .projection import compatible_alignment
            reports = genome_tracks.summaries(db)
            if len(reports) != 1 or not compatible_alignment(reports[0]):
                return None
        if fmt == "fastq" and limit is None:
            from ..read_capture import summaries
            from .targeted import panel_key
            panels = summaries(db)
            if not panels or panels[0].get("panel_key") != panel_key(build):
                return None
    metadata = readiness.get("metadata", {})
    if (not readiness.get("complete") or metadata.get("max_records") != limit
            or metadata.get("source_format") != fmt or metadata.get("genome_build") != build
            or metadata.get("agi_snapshot_id") != run.get("agi_snapshot_id")):
        return None
    if reference and (not metadata.get("agi_read_signatures")
                      or metadata.get("reference_content_sha256") != source_content_sha256(reference)):
        return None
    return {**agi_snapshot_identity_from_metadata(metadata), "status": "cached",
            "active_genome_index_complete": True, "agi_path": str(path), "stats": readiness["stats"]}


def _replace_output_paths(value, build, revision):
    """Nested alignment and FASTQ build steps also expose the AGI output."""
    if not isinstance(value, dict):
        return
    if value.get("agi_path") and Path(value["agi_path"]).resolve() == build:
        value["agi_path"] = str(revision)
    if isinstance(value.get("outputs"), dict):
        _replace_output_paths(value["outputs"], build, revision)
    for step in value.get("steps") or ():
        if isinstance(step, dict):
            _replace_output_paths(step.get("result"), build, revision)


def finish_publication(source: Path, result: dict[str, Any], run: dict[str, Any]) -> None:
    """Point callers at the durable output. Leave any unrelated build alone."""
    if result.get("status") != "completed" or not run.get("agi_build_path"):
        return
    build = Path(run["agi_build_path"])
    published = Path(run["agi_path"])
    output = (result.get("outputs") or {}).get("agi_path")
    if not output or Path(output).resolve() not in (build, published):
        return
    if source.resolve() == build.resolve():
        return
    _replace_output_paths(result, build, published)
    if "storage" not in result and published.is_file():
        storage = {"agi_snapshot_bytes": published.stat().st_size}
        if source.is_file():
            paths = [source]
            if run.get("agi_mate_digest"):
                paths.append(Path(result["fastq"]["r2"]))
            storage["original_file_bytes"] = sum(path.stat().st_size for path in paths)
        result["storage"] = storage
    release_completed_build(run)


def release_completed_build(run: dict[str, Any], *, root=None) -> None:
    """Only a complete, verified, Genomi-owned working database is disposable."""
    snapshot_id = run.get("agi_snapshot_id")
    if not snapshot_id or not run.get("agi_build_path"):
        return
    home = genomi_data_root(root).resolve()
    project = home / run["agi_id"]
    build = project / "work" / ACTIVE_GENOME_INDEX_DB_NAME
    if (project.parent != home or project.name in (".", "..") or build.resolve() != build
            or str(build) != run["agi_build_path"]):
        return
    published = immutable_agi_revision_path(build, snapshot_id)
    if str(published) != run.get("agi_path") or not published.is_file():
        return
    combined = run.get("agi_source_format") == "multi"
    if combined and not build.exists():
        # A directly published group is recoverable via its stamp until the
        # registry commit. From here on, the registry pin is authoritative.
        try:
            (build.parent / "publication.json").unlink(missing_ok=True)
        except OSError:
            pass
        return
    with _active_genome_index_build_lock(build):
        if build.is_symlink() or not build.is_file() or str(build.resolve()) != run.get("agi_build_path"):
            return
        if (build.stat().st_nlink != 1 or read_agi_snapshot_identity(build).get("agi_snapshot_id") != snapshot_id
                or not active_genome_index_readiness(published).get("complete")):
            return
        # Let SQLite retire its own WAL and sidecars. Another reader, or an
        # interrupted cleanup, should only cost space after a successful pin.
        try:
            with closing(connect_existing(build)) as connection:
                connection.execute("pragma busy_timeout = 0")
                if connection.execute("pragma journal_mode = delete").fetchone()[0] != "delete":
                    return
        except sqlite3.OperationalError:
            return
        if _has_sidecars(build):
            return
        try:
            build.unlink(missing_ok=True)
            if combined:
                (build.parent / "publication.json").unlink(missing_ok=True)
        except OSError:
            return
