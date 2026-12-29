"""Stage evidence-preserving migrations from a pinned, self-contained AGI."""

from __future__ import annotations

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import tempfile

from ._agi_readiness import _active_genome_index_readiness_from_connection, incomplete_array_rows, incomplete_bundle_rows
from ._agi_schema import (
    GROUP_TABLES, MIGRATABLE_SCHEMA_VERSIONS, SCHEMA_VERSION, _upsert_metadata, connect_existing_readonly,
)
from .depth_storage import requires_depth_rebuild
from .evidence_counts import retained_counts_valid
from .identity import mint_agi_snapshot_identity
from .migration_records import (
    CORE_TABLES, _OPTIONAL_GROUP_TABLES, MigrationBlocked, transfer_evidence,
)
from .revisions import (
    ActiveGenomeIndexArtifactIntegrityError, compute_agi_artifact_sha256,
    immutable_agi_revision_path, verify_immutable_agi_revision,
)
from .source_intake.published import _has_sidecars, publish_staged_group


def _plan(agi, state, target_version):
    meta = state["metadata"]
    version = meta.get("schema_version")
    if type(version) is not int:
        raise MigrationBlocked("missing_agi_schema", reimport=True)
    if version > target_version:
        raise MigrationBlocked("active_genome_index_schema_too_new")
    if version < min(MIGRATABLE_SCHEMA_VERSIONS):
        raise MigrationBlocked("unverified_reference_confidence", reimport=True)
    # A refreshed worker may already know how to read a later schema than
    # the process which launched the update.
    if target_version > SCHEMA_VERSION:
        return version < target_version
    if target_version != SCHEMA_VERSION or version not in MIGRATABLE_SCHEMA_VERSIONS:
        raise MigrationBlocked("unsupported_agi_schema")
    if (meta.get("active_genome_index_complete") is not True
            or meta.get("active_genome_index_build_status") != "completed"
            or meta.get("variants_complete") is False or meta.get("reference_complete") is False):
        raise MigrationBlocked("incomplete_agi_build")
    if meta.get("max_records") is not None:
        raise MigrationBlocked("sampled_agi_build", reimport=True)
    if incomplete_bundle_rows(agi, meta, state["objects"]):
        raise MigrationBlocked("incomplete_bundle_call_evidence", reimport=True)
    if incomplete_array_rows(meta):
        raise MigrationBlocked("incomplete_array_no_call_evidence", reimport=True)
    tables = {name for kind, name in state["objects"] if kind == "table" and not name.startswith("sqlite_")}
    required = set(CORE_TABLES)
    from .read_capture import TABLES
    from . import genome_tracks
    optional = TABLES | genome_tracks.TABLES
    if version >= 12:
        required.add("info_blocks")
    if version in (9, 10):
        optional.add("spans")  # Fully derived from records.
    grouped = meta.get("source_kind") == "multi_file"
    if grouped:
        required.update(GROUP_TABLES)
        optional.update(_OPTIONAL_GROUP_TABLES | {"agi_depth", "agi_depth_blocks"})
    if required - tables:
        raise MigrationBlocked("missing_agi_evidence_tables", reimport=True)
    if tables - required - optional or (grouped and version < 12):
        raise MigrationBlocked("unsupported_agi_tables")
    if (not state["stats"] or state["missing_metadata"]
            or not agi.execute("select 1 from source_header_lines limit 1").fetchone()):
        raise MigrationBlocked("incomplete_agi_evidence", reimport=True)
    from .migration_records import depth_members
    if grouped and not tables.intersection({"agi_depth", "agi_depth_blocks"}) and depth_members(agi, tables):
        raise MigrationBlocked("missing_agi_depth_track", reimport=True)
    return bool(version < target_version or state["missing_objects"] or requires_depth_rebuild(agi))


def _check_artifact(path):
    if path.is_symlink() or not path.is_file() or _has_sidecars(path):
        raise MigrationBlocked("agi_artifact_not_self_contained")
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def agi_migration_needed(agi_path, target_version):
    """Cheap planning for authorized snapshots. The worker verifies the pin before transfer."""
    path = Path(agi_path)
    _check_artifact(path)
    with closing(connect_existing_readonly(path)) as agi:
        return _plan(agi, _active_genome_index_readiness_from_connection(agi), target_version)


def _verified_identity(agi_run, agi_path):
    identity = verify_immutable_agi_revision(
        agi_path, expected_artifact_sha256=agi_run["agi_artifact_sha256"],
        expected_snapshot_id=agi_run["agi_snapshot_id"],
    )
    for field in ("agi_build_revision", "agi_snapshot_created_at", "source_content_sha256"):
        if identity[field] != agi_run.get(field):
            raise ActiveGenomeIndexArtifactIntegrityError("AGI revision metadata mismatch")
    if (identity["schema_version"] != agi_run.get("agi_schema_version")
            or (identity["genome_build"] != "auto" and identity["genome_build"] != agi_run.get("genome_build"))):
        raise ActiveGenomeIndexArtifactIntegrityError("AGI identity mismatch")
    return identity


def _write_revision(agi, agi_path, state, staged, *, portable=False):
    meta = state["metadata"]
    identity = mint_agi_snapshot_identity(
        source_content_sha256=meta["source_content_sha256"], genome_build=meta["genome_build"],
        schema_version=SCHEMA_VERSION,
        # A verified package already binds the original pin, members and header.
        # Keep those build inputs stable on retries. The schema changes the ID.
        build_revision=meta["agi_build_revision"] if portable else None,
        created_at=meta["agi_snapshot_created_at"] if portable else None,
    )
    tables = {name for kind, name in state["objects"] if kind == "table"}
    with closing(sqlite3.connect(staged.as_uri(), uri=True)) as target:
        target.row_factory = sqlite3.Row
        target.execute("pragma trusted_schema=off")
        counts = transfer_evidence(agi, target, agi_path, tables, meta["schema_version"])
        for key, value in identity.items():
            _upsert_metadata(target, key, value)
        target.commit()
    with closing(connect_existing_readonly(staged)) as target:
        result = _active_genome_index_readiness_from_connection(target)
        if (not result["complete"] or result["stats"] != state["stats"]
                or result["metadata"] != {**meta, **identity}
                or _plan(target, result, SCHEMA_VERSION) or not retained_counts_valid(target, result)
                or target.execute("pragma quick_check").fetchone()[0] != "ok"):
            raise MigrationBlocked("agi_migration_verification_failed")
    return identity, counts


def upgrade_portable_snapshot(agi, path, state, staged):
    """Convert a separately validated portable payload without touching the registry."""
    if not _plan(agi, state, SCHEMA_VERSION):
        raise MigrationBlocked("unsupported_agi_schema")
    before = _check_artifact(path)
    _, counts = _write_revision(agi, path, state, staged, portable=True)
    if before != _check_artifact(path):
        raise MigrationBlocked("agi_revision_changed")
    return counts.get("revised_measurements", 0)


@contextmanager
def staged_agi_migration(agi_run):
    """Keep the stage private until the caller has rechecked session and registry ownership."""
    agi_path = Path(agi_run["agi_path"])
    before = _check_artifact(agi_path)
    identity = _verified_identity(agi_run, agi_path)
    with closing(connect_existing_readonly(agi_path)) as agi:
        agi.execute("pragma trusted_schema=off")
        state = _active_genome_index_readiness_from_connection(agi)
        needed = _plan(agi, state, SCHEMA_VERSION)
        grouped = state["metadata"].get("source_kind") == "multi_file"
        if grouped != (agi_run.get("agi_source_format") == "multi"):
            raise MigrationBlocked("agi_membership_mismatch")
        if grouped:
            members = list(agi.execute("select digest,is_primary from agi_members order by digest"))
            if ([row[0] for row in members] != sorted(agi_run.get("agi_member_digests") or [])
                    or sum(row[1] for row in members) != 1):
                raise MigrationBlocked("agi_membership_mismatch")
        if not needed:
            yield None
            return
        # Reconstruct the logical build location from the registered revision
        # if the original working directory is no longer present.
        if len(agi_path.parents) < 3:
            raise MigrationBlocked("agi_revision_location_mismatch")
        build = agi_path.parents[2] / agi_path.parent.name
        if (immutable_agi_revision_path(build, identity["agi_snapshot_id"]) != agi_path
                or (agi_run.get("agi_build_path") and Path(agi_run["agi_build_path"]) != build)):
            raise MigrationBlocked("agi_revision_location_mismatch")
        with tempfile.TemporaryDirectory(prefix=".migration-", dir=agi_path.parent) as tmp:
            staged = Path(tmp) / "agi.sqlite"
            updated, counts = _write_revision(agi, agi_path, state, staged)
            digest = compute_agi_artifact_sha256(staged)

            @contextmanager
            def publish(*, unpublished):
                if _check_artifact(agi_path) != before:
                    raise MigrationBlocked("agi_revision_changed")
                revision = publish_staged_group(staged, build, updated["agi_snapshot_id"])
                try:
                    yield {
                        **updated, "agi_path": str(revision), "agi_build_path": str(build),
                        "agi_artifact_sha256": digest, "agi_schema_version": updated["schema_version"],
                    }
                except BaseException:
                    # A recoverable registration may already depend on this link.
                    # Roll back only our own stage before durable intent.
                    if revision.exists() and revision.samefile(staged) and unpublished(updated["agi_snapshot_id"]):
                        revision.unlink()
                    raise

            yield publish, counts
