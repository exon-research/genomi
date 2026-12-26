from __future__ import annotations

from pathlib import Path

from ...active_genome_index.coordinate_build import require_agi_build
from ...active_genome_index.revisions import (
    ActiveGenomeIndexArtifactIntegrityError,
    materialize_immutable_agi_revision,
    verify_immutable_agi_revision,
)
from .agi_inference import _resolved_intake_source_path
from .agi_records import _is_digitized_agi_record
from .normalize import (
    AGI_ACCESS_KEY,
    JsonObject,
    _attach_agi_to_user,
    _find_user_id_for_agi,
    _normalize_agi_record,
    _normalize_agi_revision_record,
    _now,
)
from .privacy_activity import GENOME_ACCESS_REVOKED, stage_privacy_event
from .storage import (
    context_authority_lock,
    load_context,
    load_registry,
    save_context_and_registry,
    save_registry,
)


def find_agi(agi_id_or_nickname: str, root: str | Path | None = None) -> JsonObject | None:
    return _find_agi(load_registry(root), agi_id_or_nickname)


def find_agi_by_intake_source(
    agi_intake_source: str | Path,
    root: str | Path | None = None,
) -> JsonObject | None:
    registry = load_registry(root)
    context = load_context(root)
    return _find_agi_by_intake_source(registry, context, agi_intake_source)


def save_agi_to_registry(run: JsonObject, root: str | Path | None = None) -> JsonObject:
    with context_authority_lock(root):
        registry = load_registry(root)
        run = _normalize_agi_record(run)
        agi_id = str(run.get("agi_id") or "")
        if not agi_id:
            return run
        previous = registry.get("agis", {}).get(agi_id)
        if isinstance(previous, dict):
            run["created_at"] = previous.get("created_at") or run.get("created_at") or _now()
            run["updated_at"] = _now()
            run = _normalize_agi_record(run)
        registry.setdefault("agis", {})[agi_id] = run
        _register_agi_revision(registry, run)
        user_id = _find_user_id_for_agi(registry, agi_id)
        if user_id:
            user = registry.get("users", {}).get(user_id)
            if isinstance(user, dict):
                _attach_agi_to_user(user, agi_id, make_active=False)
        save_registry(registry, root)
        return run


def register_current_agi_build_revision(
    agi_build_path: str | Path, *, expected_snapshot_id: str, root: str | Path | None = None
) -> JsonObject | None:
    """Pin the registered Active Genome Index built at ``agi_build_path`` to an
    immutable revision of that build as it is now.

    A two-phase parse registers the revision that exists when variants are
    ready; the reference pass then appends to the same build. Readers follow
    the registered revision, so the finished build is registered again here.
    Returns the updated record, or ``None`` when no record uses this build.
    """

    build_path = Path(agi_build_path).expanduser().resolve(strict=False)

    def _builds_here(run: object) -> bool:
        if not isinstance(run, dict) or run.get("agi_snapshot_id") != expected_snapshot_id:
            return False
        live_path = run.get("agi_build_path") or run.get("agi_path")
        return bool(live_path) and Path(str(live_path)).expanduser().resolve(strict=False) == build_path

    if not any(_builds_here(run) for run in load_registry(root).get("agis", {}).values()):
        return None
    revision = materialize_immutable_agi_revision(build_path)
    identity = {key: value for key, value in revision.items() if key not in {"agi_artifact_sha256", "agi_revision_path"}}
    with context_authority_lock(root):
        registry = load_registry(root)
        for agi_id, run in registry.get("agis", {}).items():
            if not _builds_here(run):
                continue
            updated = _normalize_agi_record(
                {
                    **run,
                    **identity,
                    "agi_schema_version": identity.get("schema_version"),
                    "agi_path": revision["agi_revision_path"],
                    "outputs": {**(run.get("outputs") or {}), "agi_path": revision["agi_revision_path"]},
                    "agi_artifact_sha256": revision["agi_artifact_sha256"],
                    "agi_build_path": str(build_path),
                    "updated_at": _now(),
                }
            )
            registry["agis"][agi_id] = updated
            _register_agi_revision(registry, updated)
            save_registry(registry, root)
            return updated
    return None


def _register_agi_revision(registry: JsonObject, run: JsonObject) -> None:
    """Remember the immutable artifact backing the run's exact snapshot."""

    agi_id = str(run.get("agi_id") or "")
    snapshot_id = str(run.get("agi_snapshot_id") or "")
    agi_path = run.get("agi_path")
    if not agi_id or not snapshot_id or not agi_path:
        return
    revision = _normalize_agi_revision_record(
        {
            "agi_id": agi_id,
            "agi_snapshot_id": snapshot_id,
            "agi_build_revision": run.get("agi_build_revision"),
            "agi_snapshot_created_at": run.get("agi_snapshot_created_at"),
            "agi_schema_version": run.get("agi_schema_version"),
            "agi_parent_snapshot_id": run.get("agi_parent_snapshot_id"),
            "agi_origin_snapshot_id": run.get("agi_origin_snapshot_id"),
            "agi_origin_measurements_changed": run.get("agi_origin_measurements_changed"),
            "agi_archive_sha256": run.get("agi_archive_sha256"),
            "source_content_sha256": run.get("source_content_sha256"),
            "genome_build": run.get("genome_build"),
            "agi_path": agi_path,
            "agi_artifact_sha256": run.get("agi_artifact_sha256"),
            "created_at": run.get("agi_snapshot_created_at") or run.get("created_at") or _now(),
        }
    )
    expected_digest = str(revision.get("agi_artifact_sha256") or "").strip().lower()
    revisions = registry.setdefault("agi_revisions", {})
    existing = revisions.get(snapshot_id)
    if isinstance(existing, dict):
        if (
            str(existing.get("agi_id") or "") != agi_id
            or Path(str(existing.get("agi_path") or "")).resolve(strict=False)
            != Path(str(agi_path)).resolve(strict=False)
            or str(existing.get("agi_artifact_sha256") or "") != expected_digest
        ):
            raise ValueError(
                "agi_snapshot_id is already registered to a different immutable artifact"
            )
        # Both records name the same artifact. Check its bytes once against
        # the registry pin, even when the caller supplied matching metadata.
        agi_path = existing["agi_path"]
    verified = verify_immutable_agi_revision(
        str(agi_path),
        expected_artifact_sha256=expected_digest,
        expected_snapshot_id=snapshot_id,
    )
    # An assignment can supply new metadata, but cannot move the existing
    # observations to another assembly. Check even for a previously seen ID.
    actual = verified.get("genome_build")
    if actual and actual != "auto" and actual != run.get("genome_build"):
        run["genome_build"] = require_agi_build(run.get("genome_build"), actual)
        revision["genome_build"] = actual
    if isinstance(existing, dict):
        for key in ("agi_parent_snapshot_id", "agi_origin_snapshot_id", "agi_archive_sha256",
                    "agi_origin_measurements_changed"):
            if existing.get(key):
                if run.get(key) and existing[key] != run[key]:
                    raise ValueError("revision_provenance_mismatch")
                run[key] = existing[key]
            elif run.get(key):
                existing[key] = run[key]
        return
    revision["agi_artifact_sha256"] = verified["agi_artifact_sha256"]
    revisions[snapshot_id] = revision


def require_registered_agi_revision(
    run: JsonObject,
    root: str | Path | None = None,
) -> JsonObject:
    """Return the registry-pinned revision for an AGI record or fail closed."""

    agi_id = str(run.get("agi_id") or "")
    snapshot_id = str(run.get("agi_snapshot_id") or "")
    if not agi_id or not snapshot_id:
        raise ActiveGenomeIndexArtifactIntegrityError(
            "The selected Active Genome Index has no registered immutable revision."
        )
    revision = load_registry(root).get("agi_revisions", {}).get(snapshot_id)
    if not isinstance(revision, dict):
        raise ActiveGenomeIndexArtifactIntegrityError(
            "The selected Active Genome Index revision is not registered."
        )
    if str(revision.get("agi_id") or "") != agi_id:
        raise ActiveGenomeIndexArtifactIntegrityError(
            "The selected Active Genome Index revision is registered to another index."
        )
    run_path = run.get("agi_path")
    revision_path = revision.get("agi_path")
    if (
        not run_path
        or not revision_path
        or Path(str(run_path)).expanduser().resolve(strict=False)
        != Path(str(revision_path)).expanduser().resolve(strict=False)
    ):
        raise ActiveGenomeIndexArtifactIntegrityError(
            "The selected Active Genome Index path does not match its registered revision."
        )
    digest = str(revision.get("agi_artifact_sha256") or "")
    if not digest:
        raise ActiveGenomeIndexArtifactIntegrityError(
            "The selected Active Genome Index revision has no registered artifact digest."
        )
    return {**run, **revision}


def reconcile_current_agi_registry(root: str | Path | None = None) -> JsonObject:
    with context_authority_lock(root):
        return _reconcile_current_agi_registry_locked(root)


def _reconcile_current_agi_registry_locked(
    root: str | Path | None,
) -> JsonObject:
    registry = load_registry(root)
    context = load_context(root)
    agis = registry.setdefault("agis", {})
    # A source path does not say whose genome a file holds: only one profile's indexes are duplicates of each other.
    owners: dict[str, set[str]] = {}
    for user_id, user in registry.get("users", {}).items():
        for agi_id in (user.get("agi_ids") or ()) if isinstance(user, dict) else ():
            owners.setdefault(str(agi_id), set()).add(str(user_id))
    groups: dict[tuple[str, frozenset[str]], list[JsonObject]] = {}
    for run in agis.values():
        if not isinstance(run, dict) or not run.get("agi_intake_source_path"):
            continue
        owned_by = frozenset(owners.get(str(run.get("agi_id")), ()))
        if owned_by:
            # An index that belongs to no profile is nobody's duplicate.
            groups.setdefault((_resolved_intake_source_path(run["agi_intake_source_path"]), owned_by), []).append(run)

    replacements: dict[str, str] = {}
    removed: list[JsonObject] = []
    for records in groups.values():
        if len(records) < 2:
            continue
        keeper = _preferred_agi_record(records)
        if not isinstance(keeper, dict):
            continue
        keeper_id = str(keeper.get("agi_id") or "")
        if not keeper_id:
            continue
        for run in records:
            agi_id = str(run.get("agi_id") or "")
            if not agi_id or agi_id == keeper_id:
                continue
            replacements[agi_id] = keeper_id
            agis.pop(agi_id, None)
            context.get("agis", {}).pop(agi_id, None)
            removed.append(
                {
                    "agi_id": agi_id,
                    "kept_agi_id": keeper_id,
                    "agi_intake_source_path": keeper.get("agi_intake_source_path"),
                }
            )

    if replacements:
        _replace_user_agi_ids(registry, replacements)
        for revision in registry.get("agi_revisions", {}).values():
            if not isinstance(revision, dict):
                continue
            revision_agi_id = str(revision.get("agi_id") or "")
            if revision_agi_id in replacements:
                revision["agi_id"] = replacements[revision_agi_id]
        active_id = str(context.get("active_agi_id") or "")
        if active_id in replacements:
            context["active_agi_id"] = replacements[active_id]
        # An approval is for the index the person approved. It does not pass to the index kept in its place.
        grants = context.get(AGI_ACCESS_KEY)
        if isinstance(grants, dict):
            for old_id in replacements:
                if grants.pop(old_id, None) is not None:
                    stage_privacy_event(context, GENOME_ACCESS_REVOKED, agi_id=old_id, basis="index_replaced")
        new_active_id = str(context.get("active_agi_id") or "")
        if new_active_id in agis:
            context.setdefault("agis", {})[new_active_id] = agis[new_active_id]
        save_context_and_registry(context, registry, root)

    return {
        "status": "completed",
        "duplicate_source_count": sum(1 for records in groups.values() if len(records) > 1),
        "removed_count": len(removed),
        "removed": removed,
    }


def _find_agi_by_intake_source(
    registry: JsonObject,
    context: JsonObject,
    agi_intake_source: str | Path,
) -> JsonObject | None:
    target = _resolved_intake_source_path(agi_intake_source)
    matches: list[JsonObject] = []
    # A session may predate a relocation. Prefer the current registered path.
    records = {**context.get("agis", {}), **registry.get("agis", {})}
    for run in records.values():
        if not isinstance(run, dict) or not run.get("agi_intake_source_path"):
            continue
        if _resolved_intake_source_path(run["agi_intake_source_path"]) == target:
            matches.append(run)
    return _preferred_agi_record(matches)


def _find_agi(registry: JsonObject, agi_id_or_nickname: str) -> JsonObject | None:
    value = str(agi_id_or_nickname or "").strip()
    if not value:
        return None
    agi = registry.get("agis", {}).get(value)
    if isinstance(agi, dict):
        return agi
    return None


def _preferred_agi_record(records: list[JsonObject]) -> JsonObject | None:
    if not records:
        return None

    def rank(run: JsonObject) -> tuple[int, int, str]:
        source_format = str(run.get("agi_source_format") or "")
        return (
            1 if _is_digitized_agi_record(run) else 0,
            1 if source_format and source_format != "source" else 0,
            str(run.get("updated_at") or ""),
        )

    return max(records, key=rank)


def _replace_user_agi_ids(registry: JsonObject, replacements: dict[str, str]) -> None:
    known_agis = registry.get("agis", {})
    for user in registry.get("users", {}).values():
        if not isinstance(user, dict):
            continue
        ids: list[str] = []
        for agi_id in [str(item) for item in user.get("agi_ids", []) if str(item)]:
            current_id = replacements.get(agi_id, agi_id)
            if current_id in known_agis and current_id not in ids:
                ids.append(current_id)
        active_id = str(user.get("active_agi_id") or "")
        if active_id:
            active_id = replacements.get(active_id, active_id)
            if active_id in known_agis and active_id not in ids:
                ids.append(active_id)
            user["active_agi_id"] = active_id if active_id in known_agis else None
        if user.get("agi_previous_ids"):
            user["agi_previous_ids"] = [replacements.get(key, key) for key in user["agi_previous_ids"]]
        user["agi_ids"] = ids
        user["updated_at"] = _now()
