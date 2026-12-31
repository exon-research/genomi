from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING

from .agi_inference import infer_agi_record
from .agi_registry import _find_agi, _find_agi_by_intake_source, require_registered_agi_revision
from .agi_selection import _selected_agi_record, active_agi_record
from .normalize import (
    AGI_ACCESS_KEY,
    AGI_REMOVED_AT_KEY,
    JsonObject,
    _empty_agi_access_status,
    _find_user,
    _grant_agi_access,
)
from .privacy_activity import GENOME_ACCESS_REVOKED, PUBLIC_LOOKUP_APPROVED, PUBLIC_LOOKUPS_HELD, record_privacy_event, stage_privacy_event
from .storage import context_authority_lock, context_scope, load_context, load_registry, save_context

if TYPE_CHECKING:
    from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed, ActiveGenomeIndexReader


class AgiApprovalRequired(PermissionError):
    pass


# Set while an operation runs that the session's approval does not cover.
SESSION_LIMITS_KEY = "session_limits"
MAX_HELD_PUBLIC_LOOKUPS = 20
_genome_withheld: ContextVar[bool] = ContextVar("agi_genome_withheld", default=False)


@contextmanager
def genome_withheld():
    """Run a call as if no genome were approved."""
    token = _genome_withheld.set(True)
    try:
        yield
    finally:
        _genome_withheld.reset(token)


@contextmanager
def genome_available():
    """Run a nested call that the session's approval covers."""
    token = _genome_withheld.set(False)
    try:
        yield
    finally:
        _genome_withheld.reset(token)


def open_approved_agi_revision(
    run: JsonObject, *, need: ActiveGenomeIndexNeed, genome_build: str | None,
) -> ActiveGenomeIndexReader:
    """Bind each personal read to the current grant and registered revision."""
    from ...active_genome_index.active_genome_index import open_reader
    from ..job_context import require_job_revision

    require_job_revision(run)
    grant = agi_access_status(run.get("agi_id"))
    if not grant["approved"]:
        raise AgiApprovalRequired("Active Genome Index access is not approved in this session.")
    revision = require_registered_agi_revision(run)
    reader = open_reader(
        Path(str(revision["agi_path"])),
        need=need,
        genome_build=genome_build,
        expected_artifact_sha256=str(revision["agi_artifact_sha256"]),
        expected_snapshot_id=str(revision["agi_snapshot_id"]),
        agi_verification_scope=(context_scope(), grant["agi_id"], grant["approved_at"]),
    )
    return reader.for_personal_evidence()


def approve_agi_access(
    *,
    agi_id: str | None = None,
    source: str | Path | None = None,
    user_id: str | None = None,
    nickname: str | None = None,
    reason: str | None = None,
    read_targets: JsonObject | None = None,
    confirm_public_lookups: bool = False,
    root: str | Path | None = None,
) -> JsonObject:
    with context_authority_lock(root):
        context = load_context(root)
        registry = load_registry(root)
        run = _resolve_access_target(
            registry,
            context,
            agi_id=agi_id,
            source=source,
            user_id=user_id,
            nickname=nickname,
            root=root,
        )
        if not isinstance(run, dict):
            named = agi_id or source or user_id or nickname
            if named or read_targets or not confirm_public_lookups:
                raise KeyError(str(named or context.get("active_agi_id") or "active_agi_id"))
            # A chat with no genome can still hold each public lookup for the person.
            # It approves no genome read, so a limit on genome reads stays as the person set it.
            earlier = _limits(context)
            context[SESSION_LIMITS_KEY] = {
                **earlier, "public_lookups": earlier.get("public_lookups") or {"pending": {}, "approved": []},
            }
            save_context(context, root)
            record_privacy_event(PUBLIC_LOOKUPS_HELD, root=root)
            return {
                "status": "completed",
                "active_agi_id": None,
                "active_genome_index_access": agi_access_status(None, context=context, root=root),
            }
        target_agi_id = str(run.get("agi_id") or "")
        context.setdefault("agis", {})[target_agi_id] = run
        context["active_agi_id"] = target_agi_id
        _grant_agi_access(
            context,
            target_agi_id,
            reason=reason or "User approved Active Genome Index access for this session.",
            basis="approval_given",
            read_target_counts={name: len(named) for name, named in read_targets.items()} if read_targets else None,
            public_lookups="confirm_each" if confirm_public_lookups else None,
        )
        earlier = _limits(context)
        limits: JsonObject = {}
        if read_targets:
            limits["read_targets"] = read_targets
        if confirm_public_lookups:
            limits["public_lookups"] = earlier.get("public_lookups") or {"pending": {}, "approved": []}
        context[SESSION_LIMITS_KEY] = limits
        removed = sorted(name for name in earlier if name not in limits)
        save_context(context, root)
        return {
            "status": "completed",
            "active_agi_id": target_agi_id,
            "active_genome_index_access": agi_access_status(target_agi_id, context=context, root=root),
            **({"session_limits_removed": removed} if removed else {}),
        }


def revoke_agi_access(*, agi_id: str | None = None, root: str | Path | None = None) -> JsonObject:
    with context_authority_lock(root):
        context = load_context(root)
        grants = context.setdefault(AGI_ACCESS_KEY, {})
        if not isinstance(grants, dict):
            grants = {}
            context[AGI_ACCESS_KEY] = grants
        revoked = [str(agi_id)] if agi_id else list(grants)
        for revoked_agi_id in revoked:
            if grants.pop(revoked_agi_id, None) is not None:
                stage_privacy_event(context, GENOME_ACCESS_REVOKED, agi_id=revoked_agi_id, basis="approval_withdrawn")
        save_context(context, root)
        return {
            "status": "completed",
            "revoked_agi_id": str(agi_id) if agi_id else None,
            "revoked_all": not bool(agi_id),
            "active_genome_index_access": agi_access_status(context.get("active_agi_id"), context=context, root=root),
        }


def agi_access_approved(
    agi: str | JsonObject | None = None,
    *,
    context: JsonObject | None = None,
    root: str | Path | None = None,
) -> bool:
    state = context if context is not None else load_context(root)
    if agi is None:
        run = active_agi_record(state, root=root)
        agi_id = str(run.get("agi_id") or "") if isinstance(run, dict) else str(state.get("active_agi_id") or "")
    elif isinstance(agi, dict):
        agi_id = str(agi.get("agi_id") or "")
    else:
        agi_id = str(agi or "")
    return bool(agi_access_status(agi_id, context=state, root=root).get("approved"))


def active_accessible_agi_record(context: JsonObject | None = None, root: str | Path | None = None) -> JsonObject | None:
    # Selection and approval must see the same registered revision, including removals.
    with context_authority_lock(root):
        state = context if context is not None else load_context(root)
        registry = load_registry(root)
    active = _selected_agi_record(state, registry)
    if active is not None and _approved_grant(state, str(active.get("agi_id") or ""), root, registry):
        return active
    return None


def agi_access_status(
    agi_id: object | None,
    *,
    context: JsonObject | None = None,
    root: str | Path | None = None,
) -> JsonObject:
    state = context if context is not None else load_context(root)
    target = str(agi_id or "")
    if not target:
        return {**_empty_agi_access_status(None), **_limits_status(state)}
    grant = _approved_grant(state, target, root)
    if grant is not None:
        return {
            "agi_id": target,
            "approved": True,
            "approved_at": grant.get("approved_at"),
            "scope": grant.get("scope") or "session",
            "reason": grant.get("reason"),
            **_limits_status(state),
        }
    return {**_empty_agi_access_status(target), **_limits_status(state)}


def _approved_grant(
    state: JsonObject, target: str, root: str | Path | None, registry: JsonObject | None = None,
) -> JsonObject | None:
    grants = state.get(AGI_ACCESS_KEY)
    grant = grants.get(target) if isinstance(grants, dict) else None
    if not target or not isinstance(grant, dict) or not grant.get("approved") or _genome_withheld.get():
        return None
    if registry is None:
        registry = load_registry(root)
    # An earlier approval cannot reopen an index registered again under the same id.
    removed_at = (registry.get(AGI_REMOVED_AT_KEY) or {}).get(target) or ""
    if target in (registry.get("agis") or {}) and str(grant.get("approved_at") or "") > removed_at:
        return grant
    return None


def _limits(context: JsonObject) -> JsonObject:
    limits = context.get(SESSION_LIMITS_KEY)
    return limits if isinstance(limits, dict) else {}


def _limits_status(context: JsonObject) -> JsonObject:
    limits = _limits(context)
    return {
        **({"read_targets": limits["read_targets"]} if limits.get("read_targets") else {}),
        **({"public_lookups": "confirm_each"} if isinstance(limits.get("public_lookups"), dict) else {}),
    }


def session_read_targets(root: str | Path | None = None, *, context: JsonObject | None = None) -> JsonObject | None:
    """The genes and variants this session's genome reads are limited to, whichever genome a call names.

    The limit stays until the person's next approval states the limits afresh: selecting,
    parsing, restoring or revoking a genome does not lift it.
    """
    return _limits(context if context is not None else load_context(root)).get("read_targets") or None


def confirms_public_lookups(root: str | Path | None = None) -> bool:
    return isinstance(_limits(load_context(root)).get("public_lookups"), dict)


def take_public_lookup_approval(request_sha256: str, request: JsonObject, root: str | Path | None = None) -> bool:
    """True when the person approved this exact request; the approval covers one run of it.

    Otherwise the request is kept for their answer.
    """
    with context_authority_lock(root):
        context = load_context(root)
        lookups = _limits(context).get("public_lookups")
        if not isinstance(lookups, dict):
            return True
        if request_sha256 in lookups["approved"]:
            lookups["approved"].remove(request_sha256)
            save_context(context, root)
            return True
        if request_sha256 not in lookups["pending"]:
            lookups["pending"][request_sha256] = request
            for stale in list(lookups["pending"])[:-MAX_HELD_PUBLIC_LOOKUPS]:
                del lookups["pending"][stale]
            save_context(context, root)
        return False


def approve_public_lookup(request_sha256: str, root: str | Path | None = None) -> JsonObject:
    """Record the person's approval of one request Genomi held for them."""
    with context_authority_lock(root):
        context = load_context(root)
        lookups = _limits(context).get("public_lookups")
        if not isinstance(lookups, dict) or request_sha256 not in lookups["pending"]:
            raise KeyError(request_sha256)
        request = lookups["pending"].pop(request_sha256)
        lookups["approved"].append(request_sha256)
        save_context(context, root)
        record_privacy_event(
            PUBLIC_LOOKUP_APPROVED, root=root, operation=request.get("operation"), sources=request.get("sources"),
        )
        return {"status": "completed", "approved_public_lookup": {**request, "request_sha256": request_sha256}}


def access_target(
    *,
    agi_id: str | None = None,
    source: str | Path | None = None,
    user_id: str | None = None,
    nickname: str | None = None,
    root: str | Path | None = None,
) -> JsonObject | None:
    """The index an approval with these names would open, as Genomi itself knows it."""
    try:
        run = _resolve_access_target(
            load_registry(root), load_context(root),
            agi_id=agi_id, source=source, user_id=user_id, nickname=nickname, root=root,
        )
    except (KeyError, OSError, ValueError):
        return None
    if not isinstance(run, dict) or not run.get("agi_id"):
        return None
    intake = run.get("agi_intake_source_path")
    return {
        "agi_id": str(run["agi_id"]),
        "source_file_name": Path(str(intake)).name if intake else None,
        "source_format": run.get("agi_source_format"),
        "created_at": run.get("created_at"),
    }


def _resolve_access_target(
    registry: JsonObject,
    context: JsonObject,
    *,
    agi_id: str | None,
    source: str | Path | None,
    user_id: str | None,
    nickname: str | None,
    root: str | Path | None,
) -> JsonObject | None:
    if source:
        existing = _find_agi_by_intake_source(registry, context, source)
        if isinstance(existing, dict):
            return existing
        inferred = infer_agi_record(source, status="set", root=root)
        stored = registry.get("agis", {}).get(str(inferred.get("agi_id") or ""))
        return stored if isinstance(stored, dict) else inferred
    if agi_id:
        return _find_agi(registry, agi_id)
    if user_id or nickname:
        user = _find_user(registry, user_id or nickname)
        active_id = str(user.get("active_agi_id") or "") if isinstance(user, dict) else ""
        run = registry.get("agis", {}).get(active_id)
        return run if isinstance(run, dict) else None
    active = active_agi_record(context, root=root)
    return active if isinstance(active, dict) else None
