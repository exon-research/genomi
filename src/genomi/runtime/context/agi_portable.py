"""Bind a self-contained AGI revision to a local owner and this session only."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
from typing import Callable

from ...active_genome_index import archive, portable
from ...active_genome_index.portable.container import digest, require
from .. import paths
from ..job_context import require_job_revision
from ..private_storage import ensure_private_directory
from .agi_access import active_accessible_agi_record, agi_access_status
from .agi_originals import original_digests
from .agi_detached import DetachedSnapshot, register_detached
from .agi_registry import require_registered_agi_revision
from .normalize import (
    _attach_agi_to_user,
    _ensure_user_record,
    _find_user,
    _grant_agi_access,
)
from .storage import context_authority_lock, load_context, load_registry, save_context_and_registry


def _approved_revision(snapshot: str) -> dict:
    with context_authority_lock():
        selected = active_accessible_agi_record()
        require(selected and selected.get("agi_snapshot_id") == snapshot, "approved_active_snapshot_required")
        run = require_registered_agi_revision(selected)
        # Jobs addressed by snapshot pin the immutable registry entry, without
        # the active profile's additional paths and sample label.
        require_job_revision(load_registry()["agi_revisions"][snapshot])
        require(selected.get("agi_archive_sha256") == run.get("agi_archive_sha256"), "archive_membership_mismatch")
        run["agi_member_digests"] = sorted(set(original_digests(run)))
        return run


def prepare_transfer() -> dict:
    from ...active_genome_index.portable import transfer

    return transfer.prepare(paths.genomi_data_root())


def export_transfer(snapshot: str, destination: str, recipient: str, *, overwrite: bool = False,
                    companion: tuple[Callable[[Path], dict], str] | None = None,
                    include_personal_evidence: bool = False) -> dict:
    """Seal the approved index. ``companion`` writes one file of the caller's own for this genome,
    sealed beside the index under the given suffix when the caller wrote anything."""
    from ...active_genome_index.portable import evidence_bundle, transfer

    run = _approved_revision(snapshot)

    @contextmanager
    def publication():
        # A large export can outlive the original selection or its grant.
        with context_authority_lock():
            current = _approved_revision(snapshot)
            require(current["agi_artifact_sha256"] == run["agi_artifact_sha256"], "backup_input_changed")
            yield

    dest_path = paths.expand_user_path(destination)
    with tempfile.TemporaryDirectory(dir=paths.genomi_data_root()) as staging:
        plain = Path(staging) / "companion"
        carried = companion[0](plain) if companion else {}
        sealed = transfer.seal(run, dest_path, recipient, Path(staging),
                               publication=publication(), overwrite=overwrite,
                               companion=(plain, companion[1]) if os.path.lexists(plain) else None)
        evidence_info: dict = {}
        if include_personal_evidence and run.get("work_dir"):
            ev_plain = Path(staging) / "evidence.bundle"
            ev_meta = evidence_bundle.write_personal_evidence_bundle(
                run["work_dir"],
                ev_plain,
                agi_snapshot_id=snapshot,
                agi_origin_snapshot_id=run.get("agi_origin_snapshot_id"),
            )
            if ev_plain.is_file():
                ev_dest = dest_path.with_name(
                    dest_path.name.removesuffix(".agi.age") + evidence_bundle.EVIDENCE_TRANSFER_SUFFIX
                )
                ev_sha, ev_size = transfer.seal_extra_file(ev_plain, ev_dest, recipient, overwrite=overwrite)
                evidence_info = {
                    "evidence_file_name": ev_dest.name,
                    "evidence_sha256": ev_sha,
                    "evidence_size_bytes": ev_size,
                    "carried_prediction_models": ev_meta["carried_prediction_models"],
                    "carried_finding_snapshots": ev_meta["carried_finding_snapshots"],
                }
            else:
                evidence_info = {
                    "carried_prediction_models": [],
                    "carried_finding_snapshots": False,
                }
        return {**sealed, **carried, **evidence_info}


@dataclass(frozen=True)
class _Replacement:
    user_id: str
    agi_id: str
    agi_snapshot_id: str
    approved_at: str


def _replacement_target(nickname: str, snapshot: str) -> _Replacement:
    with context_authority_lock():
        run = _approved_revision(snapshot)
        registry = load_registry()
        user = _find_user(registry, nickname)
        agi_id = run["agi_id"]
        require(user and user["nickname"].casefold() == nickname.casefold()
                and user.get("active_agi_id") == agi_id
                and registry["agis"][agi_id].get("agi_snapshot_id") == snapshot,
                "replacement_target_mismatch")
        return _Replacement(user["user_id"], agi_id, snapshot, agi_access_status(agi_id)["approved_at"])


def restore_transfer(backup: str, sha256: str, nickname: str, *, replace_agi_snapshot_id: str | None = None,
                     companion: tuple[str, str] | None = None,
                     read_companion: Callable[[Path | None, str, tuple[Path, str] | None], Callable[[tuple[str, str]], dict]] | None = None,
                     keep_replaced: Callable[[Path, str, tuple[str, str]], dict] | None = None,
                     evidence: tuple[str, str] | None = None) -> dict:
    """Restore the index. ``companion`` is a sealed file and its digest. ``read_companion`` checks it against
    the snapshot the index was copied from and returns what to run once the index is selected and approved,
    so a companion that is malformed or belongs to another index stops the restore before anything is kept.
    Both callbacks receive the published index and snapshot IDs so a later selection cannot redirect them."""
    from ...active_genome_index.portable import evidence_bundle, transfer

    target = _replacement_target(nickname, replace_agi_snapshot_id) if replace_agi_snapshot_id is not None else None
    home = ensure_private_directory(paths.genomi_data_root())
    with tempfile.TemporaryDirectory(dir=home) as staging:
        verified, size = transfer.unseal(paths.expand_user_path(backup), sha256, home, Path(staging))
        plain = None
        if companion:
            plain = Path(staging) / "companion"
            transfer.unseal_companion(paths.expand_user_path(companion[0]), companion[1], home, plain)
        verified_evidence = None
        if evidence:
            ev_plain = Path(staging) / "evidence.bundle"
            transfer.unseal_companion(paths.expand_user_path(evidence[0]), evidence[1], home, ev_plain)
            verified_evidence = evidence_bundle.read_and_verify_evidence_bundle(
                ev_plain,
                None,
                expected_origin_snapshot_id=verified.metadata["agi_origin_snapshot_id"],
                staging=Path(staging),
            )
        previous = (_project_dir(target.agi_id), target.agi_id) if target else None
        keep_companion = read_companion(plain, verified.metadata["agi_origin_snapshot_id"], previous) if read_companion else None
        restored = {**_publish(verified, nickname, home, target), "sha256": sha256, "size_bytes": size}
        destination = (restored["agi_id"], restored["agi_snapshot_id"])
        if verified_evidence is not None:
            work_dir = _work_dir(restored["agi_id"])
            restored.update(evidence_bundle.restore_verified_evidence_bundle(verified_evidence, work_dir))
        kept = keep_companion(destination) if keep_companion else {}
        if previous and keep_replaced:
            replaced = keep_replaced(*previous, destination)
            kept = {**kept, **replaced, "warnings": [*kept.get("warnings", []), *replaced.get("warnings", [])]}
        return {**restored, **{key: value for key, value in kept.items() if value != []}}


def _project_dir(agi_id: str) -> Path:
    with context_authority_lock():
        return Path(load_registry()["agis"][agi_id]["project_dir"])


def _work_dir(agi_id: str) -> Path:
    with context_authority_lock():
        return Path(load_registry()["agis"][agi_id]["work_dir"])


def export_backup(snapshot: str, destination: str, *, include_personal_evidence: bool = False) -> dict:
    from ...active_genome_index.portable import evidence_bundle

    target = paths.expand_user_path(destination)
    require(target.suffix == ".agi", "agi_file_required")
    require(not os.path.lexists(target), "destination_exists")
    run = _approved_revision(snapshot)
    lease = archive.ensure_lease() if run.get("agi_archive_sha256") else nullcontext()
    with lease, tempfile.TemporaryDirectory(dir=paths.genomi_data_root()) as staging:
        exported = portable.export(run, target, Path(staging))
        if include_personal_evidence and run.get("work_dir"):
            ev_dest = target.with_name(
                target.name.removesuffix(".agi") + evidence_bundle.EVIDENCE_BACKUP_SUFFIX
            )
            require(not os.path.lexists(ev_dest), "destination_exists")
            ev_meta = evidence_bundle.write_personal_evidence_bundle(
                run["work_dir"],
                ev_dest,
                agi_snapshot_id=snapshot,
                agi_origin_snapshot_id=run.get("agi_origin_snapshot_id"),
            )
            if ev_dest.is_file():
                exported.update(
                    evidence_bundle_file_name=ev_dest.name,
                    evidence_bundle_sha256=ev_meta["sha256"],
                    evidence_bundle_size_bytes=ev_meta["size_bytes"],
                    carried_prediction_models=ev_meta["carried_prediction_models"],
                    carried_finding_snapshots=ev_meta["carried_finding_snapshots"],
                )
            else:
                exported.update(
                    carried_prediction_models=[],
                    carried_finding_snapshots=False,
                )
        return exported


def verify_backup(backup: str, sha256: str | None) -> dict:
    with tempfile.TemporaryDirectory() as staging:
        return portable.verify(paths.expand_user_path(backup), sha256, Path(staging)).result()


def _owner(registry: dict, verified: portable.Backup, nickname: str) -> dict:
    """Check every related input before importing any objects or assigning a user."""
    data = verified.metadata
    user = _ensure_user_record(registry, nickname=nickname)
    require(user["nickname"].casefold() == nickname.casefold(), "member_owner_mismatch")
    members = set(data["agi_member_digests"])
    related = set()
    for key, other in registry["agis"].items():
        if (members.intersection(original_digests(other))
                or other.get("agi_snapshot_id") in (data["agi_snapshot_id"], data["agi_origin_snapshot_id"])):
            related.add(key)
    for other in registry["users"].values():
        if other["user_id"] != user["user_id"]:
            require(not related.intersection(other.get("agi_ids", [])), "member_owner_mismatch")
    return user


def restore_backup(
    backup: str,
    sha256: str,
    nickname: str,
    *,
    evidence_bundle_spec: tuple[str, str] | None = None,
) -> dict:
    from ...active_genome_index.portable import evidence_bundle

    digest(sha256)
    home = ensure_private_directory(paths.genomi_data_root())
    with tempfile.TemporaryDirectory(dir=home) as staging:
        verified = portable.verify(paths.expand_user_path(backup), sha256, Path(staging))
        verified_evidence = None
        if evidence_bundle_spec:
            verified_evidence = evidence_bundle.read_and_verify_evidence_bundle(
                paths.expand_user_path(evidence_bundle_spec[0]),
                evidence_bundle_spec[1],
                expected_origin_snapshot_id=verified.metadata["agi_origin_snapshot_id"],
                staging=Path(staging),
            )
        lease = archive.ensure_lease() if verified.metadata.get("agi_archive_sha256") else nullcontext()
        with lease:
            restored = _publish(verified, nickname, home)
        if verified_evidence is not None:
            restored.update(
                evidence_bundle.restore_verified_evidence_bundle(
                    verified_evidence,
                    _work_dir(restored["agi_id"]),
                )
            )
        return restored


def _publish(verified: portable.Backup, nickname: str, home: Path, target: _Replacement | None = None) -> dict:
    # Importing all archived blocks may take minutes. Recheck ownership
    # under the authority lock after the content-addressed import.
    with context_authority_lock():
        _owner(load_registry(), verified, nickname)
    verified.import_archive()
    with context_authority_lock():
        registry = load_registry()
        context = load_context()
        user = _owner(registry, verified, nickname)
        if target:
            require(_replacement_target(nickname, target.agi_snapshot_id) == target, "replacement_target_changed")
            require(verified.metadata["agi_snapshot_id"] != target.agi_snapshot_id, "same_agi_snapshot")
        previously_registered = set(registry["agis"])
        # Only a locally verified conversion can mark a correction. This flag is
        # never accepted from a package or inferred from its origin ID.
        metadata = dict(verified.metadata)
        if verified.upgrade and verified.upgrade.revised_measurements:
            metadata["agi_origin_measurements_changed"] = True
        staged = DetachedSnapshot(metadata, verified.agi_path, verified.artifact_sha256, "portable")
        run = register_detached(registry, staged, home)
        agi_id = run["agi_id"]
        if target:
            # Keep the old project and its ownership intact. Never reuse its
            # ID for incoming data, since session approvals are keyed by ID.
            user["agi_ids"] = [agi_id if key == target.agi_id else key
                               for key in user["agi_ids"] if key != agi_id] + [target.agi_id]
            user.setdefault("agi_previous_ids", []).append(target.agi_id)
        _attach_agi_to_user(user, agi_id, make_active=True)
        context["active_user_id"] = user["user_id"]
        context["active_agi_id"] = agi_id
        context.setdefault("agis", {})[agi_id] = run
        context["shared_evidence_db"] = run["shared_evidence_db"]
        _grant_agi_access(context, agi_id, reason="User restored this AGI backup in this session.", basis="backup_restored")
        try:
            save_context_and_registry(context, registry)
        except BaseException:
            from .storage import discard_unpublished_project
            if agi_id not in previously_registered:
                discard_unpublished_project(agi_id, home)
            raise
    result = {**verified.result(), "agi_id": agi_id}
    if target:
        result.update(previous_agi_id=target.agi_id, previous_agi_snapshot_id=target.agi_snapshot_id)
    return result
