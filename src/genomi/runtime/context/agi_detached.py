"""Publish a verified self-contained snapshot with no link to external inputs."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
from typing import Literal

from ...active_genome_index.identity import agi_snapshot_identity_from_metadata
from ...active_genome_index.portable.container import require
from ...active_genome_index.revisions import immutable_agi_revision_path
from ...evidence import init_evidence_db
from .. import paths
from ..private_storage import _fsync_directory, ensure_private_directory
from .agi_registry import _register_agi_revision, require_registered_agi_revision
from .normalize import _normalize_agi_record, _now


@dataclass(frozen=True, repr=False)
class DetachedSnapshot:
    metadata: dict
    agi_path: Path
    agi_artifact_sha256: str
    kind: Literal["portable", "reanalysis"]


def _new_record(verified: DetachedSnapshot, home: Path, agi_id: str) -> dict:
    data = verified.metadata
    project = home / agi_id
    work = ensure_private_directory(project / paths.WORK_DIR_NAME, private_root=home)
    evidence = ensure_private_directory(project / paths.EVIDENCE_DIR_NAME, private_root=home)
    reference = ensure_private_directory(project / paths.REFERENCE_DIR_NAME, private_root=home)
    build = work / paths.ACTIVE_GENOME_INDEX_DB_NAME
    revision = immutable_agi_revision_path(build, data["agi_snapshot_id"])
    ensure_private_directory(revision.parent, private_root=home)
    verified.agi_path.chmod(0o400)
    os.link(verified.agi_path, revision)
    _fsync_directory(revision.parent)
    evidence_db = evidence / paths.EVIDENCE_DB_NAME
    init_evidence_db(evidence_db)
    return _normalize_agi_record({
        **agi_snapshot_identity_from_metadata(data),
        **{key: data[key] for key in (
            "agi_source_format", "agi_source_kind", "agi_source_provider",
            "agi_origin_snapshot_id", "agi_origin_measurements_changed", "agi_parent_snapshot_id",
            "agi_member_digests", "agi_mate_digest", "agi_archive_sha256",
        ) if key in data},
        "agi_id": agi_id,
        "agi_schema_version": data["schema_version"],
        "agi_artifact_sha256": verified.agi_artifact_sha256,
        "sample_slug": agi_id,
        "status": "parsed",
        "project_dir": str(project),
        "work_dir": str(work),
        "evidence_dir": str(evidence),
        "reference_dir": str(reference),
        "evidence_db": str(evidence_db),
        "shared_evidence_db": str(paths.shared_evidence_db_path()),
        "agi_path": str(revision),
        "agi_build_path": str(build),
        "matches": str(work / paths.CLINVAR_MATCHES_NAME),
        "candidate_inventory": str(work / paths.CLINVAR_CANDIDATES_NAME),
        "created_at": _now(),
        "updated_at": _now(),
    })


def register_detached(registry: dict, verified: DetachedSnapshot, home: Path) -> dict:
    # Revision paths are absolute and resolve parent aliases such as macOS /var.
    home = ensure_private_directory(home).resolve(strict=True)
    artifact = verified.agi_artifact_sha256
    agi_id = f"{verified.kind}-sha256-{artifact}"
    snapshot = verified.metadata["agi_snapshot_id"]
    existing = registry["agis"].get(agi_id)
    if existing:
        require(existing.get("agi_snapshot_id") == snapshot
                and existing.get("agi_artifact_sha256") == artifact, "backup_revision_conflict")
        pin = require_registered_agi_revision(existing)
        target = immutable_agi_revision_path(home / agi_id / paths.WORK_DIR_NAME / paths.ACTIVE_GENOME_INDEX_DB_NAME,
                                             snapshot)
        require(pin["agi_artifact_sha256"] == artifact and pin["agi_path"] == str(target)
                and target.resolve(strict=False) == target, "backup_revision_conflict")
        if not os.path.lexists(target):
            ensure_private_directory(target.parent, private_root=home)
            verified.agi_path.chmod(0o400)
            os.link(verified.agi_path, target)
            _fsync_directory(target.parent)
        _register_agi_revision(registry, existing)
        return existing
    require(snapshot not in registry["agi_revisions"], "backup_revision_conflict")
    project = home / agi_id
    project.mkdir(mode=0o700)
    try:
        run = _new_record(verified, home, agi_id)
        _register_agi_revision(registry, run)
    except BaseException:
        # Only this attempt's unpublished, exclusively created project.
        shutil.rmtree(project)
        raise
    registry["agis"][agi_id] = run
    return run
