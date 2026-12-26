"""Session-authorized AGI maintenance without resolving or reading original sources."""

from __future__ import annotations

import sqlite3

from ...active_genome_index.migration import MigrationBlocked, agi_migration_needed, staged_agi_migration
from ...active_genome_index.revisions import ActiveGenomeIndexArtifactIntegrityError
from .agi_access import agi_access_approved
from .agi_originals import original_digests
from .agi_registry import _register_agi_revision, require_registered_agi_revision
from .normalize import AGI_ACCESS_KEY, JsonObject, _normalize_agi_record, _now
from .storage import (
    agi_revision_unpublished,
    context_authority_lock,
    load_context,
    load_registry,
    save_context_and_registry,
)


def _target(agi_snapshot_id, context, registry):
    revision = registry["agi_revisions"].get(agi_snapshot_id, {})
    agi_id = revision.get("agi_id")
    if not agi_id and any(
        agi_access_approved(candidate, context=context) and candidate.get("agi_snapshot_id") == agi_snapshot_id
        for candidate in registry["agis"].values()
    ):
        raise MigrationBlocked("agi_revision_pin_missing", reimport=True)
    if not agi_id or not agi_access_approved(agi_id, context=context):
        raise MigrationBlocked("agi_session_approval_required")
    run = registry["agis"].get(agi_id)
    if not run or run.get("agi_snapshot_id") != agi_snapshot_id:
        raise MigrationBlocked("agi_snapshot_superseded")
    # Check both pointers. A registry pin can never be substituted by a newer
    # build with the same input filename, sample label or logical AGI ID.
    pinned = require_registered_agi_revision(run)
    for key in ("agi_artifact_sha256", "agi_build_revision", "agi_snapshot_created_at",
                "source_content_sha256", "agi_schema_version", "genome_build",
                "agi_parent_snapshot_id", "agi_origin_snapshot_id", "agi_archive_sha256",
                "agi_origin_measurements_changed"):
        if run.get(key) != pinned.get(key):
            raise MigrationBlocked("agi_revision_pin_mismatch")
    digests = set(original_digests(run))
    related = {agi_id}
    related.update(key for key, other in registry["agis"].items()
                   if digests.intersection(original_digests(other)))
    owners = sorted(uid for uid, user in registry["users"].items()
                    if related.intersection(user.get("agi_ids", ())))
    if len(owners) > 1 or (run.get("agi_source_format") == "multi" and
                           (not owners or agi_id not in registry["users"][owners[0]]["agi_ids"])):
        raise MigrationBlocked("agi_owner_unresolved")
    return run, owners, context[AGI_ACCESS_KEY][agi_id]


def _blocked(error):
    if isinstance(error, MigrationBlocked):
        result = {"status": "blocked", "reason": error.reason}
        if error.reimport:
            result["next_actions"] = [{"operation": "genomi.parse_source", "action": "request_original_reimport"}]
        elif error.reason == "agi_session_approval_required":
            result["next_actions"] = [{"operation": "active_genome_index.approve_access"}]
        elif error.reason == "active_genome_index_schema_too_new":
            result["next_actions"] = [{"operation": "genomi.install"}]
        return result
    if isinstance(error, ActiveGenomeIndexArtifactIntegrityError):
        return {"status": "blocked", "reason": "agi_revision_integrity_failed"}
    if isinstance(error, OSError):
        return {"status": "blocked", "reason": "agi_storage_unavailable"}
    return {"status": "blocked", "reason": "agi_migration_verification_failed"}


def migrate_agi(agi_snapshot_id: str) -> JsonObject:
    try:
        with context_authority_lock():
            original = _target(agi_snapshot_id, load_context(), load_registry())
        run = original[0]
        # Build privately outside the registry lock. Recheck authority and the
        # exact pointer before publishing and preserve every historical pin.
        with staged_agi_migration(run) as staged, context_authority_lock():
            context, registry = load_context(), load_registry()
            if _target(agi_snapshot_id, context, registry) != original:
                raise MigrationBlocked("agi_registry_changed")
            if staged is None:
                return {"status": "completed", "migration": "already_current", "agi_snapshot_id": agi_snapshot_id}
            publish, counts = staged
            with publish(unpublished=agi_revision_unpublished) as revision:
                updated = _normalize_agi_record({
                    **run, **revision,
                    "genome_build": run.get("genome_build") or revision["genome_build"],
                    "outputs": {**(run.get("outputs") or {}), "agi_path": revision["agi_path"]},
                    "updated_at": _now(),
                })
                _register_agi_revision(registry, updated)
                # The relation must survive a crash between the registry and session writes.
                # It describes this revision only. A later build cannot inherit it.
                registry["agi_revisions"][updated["agi_snapshot_id"]]["agi_migration"] = {
                    "previous_agi_snapshot_id": agi_snapshot_id,
                    "revised_measurements": counts.get("revised_measurements", 0),
                }
                registry["agis"][run["agi_id"]] = updated
                context["agis"][run["agi_id"]] = updated
                save_context_and_registry(context, registry)
            return {
                "status": "completed", "migration": "migrated",
                "previous_agi_snapshot_id": agi_snapshot_id,
                "agi_snapshot_id": updated["agi_snapshot_id"],
                "agi_schema_version": updated["agi_schema_version"],
                "verified": counts,
            }
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, OverflowError) as error:
        return _blocked(error)


def schedule_agi_migrations(target_version: int) -> JsonObject:
    """Update only the current session's approved snapshots. Never auto-reparse an intake path."""
    from .. import background_jobs

    context, registry = load_context(), load_registry()
    launched, skipped = [], []
    checked = 0
    for agi_id, run in registry["agis"].items():
        if not agi_access_approved(agi_id, context=context):
            continue
        checked += 1
        snapshot_id = run.get("agi_snapshot_id")
        entry = {"agi_snapshot_id": snapshot_id, "stored_agi_schema_version": run.get("agi_schema_version")}
        try:
            if not snapshot_id or snapshot_id not in registry["agi_revisions"]:
                raise MigrationBlocked("agi_revision_pin_missing", reimport=True)
            if _target(snapshot_id, context, registry)[0] != run:
                raise MigrationBlocked("agi_revision_pin_mismatch")
            if not agi_migration_needed(run["agi_path"], target_version):
                continue
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, OverflowError) as error:
            skipped.append({**entry, **_blocked(error)})
            continue
        try:
            job = background_jobs.start_operation_job("active_genome_index.migrate", {"agi_snapshot_id": snapshot_id})
            launched.append({
                **entry, "job_id": job["job_id"], "reused_existing": bool(job.get("reused_existing")),
                "check": {"operation": "genomi.check_background_job", "params": {"job_id": job["job_id"]}},
            })
        except Exception:
            skipped.append({**entry, "status": "blocked", "reason": "migration_launch_failed"})
    return {
        "scope": "session_approved", "effective_agi_schema_version": target_version,
        "checked": checked, "stale": len(launched) + len(skipped), "launched": launched, "skipped": skipped,
    }
