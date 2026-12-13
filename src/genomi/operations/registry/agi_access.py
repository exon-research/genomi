"""The single sanctioned way a handler obtains a readable Active Genome Index.

``open_agi`` composes the two gates that used to be stamped by hand in every
handler:

- **Authorization** — resolve the target run (explicit ``agi_path``/``agi_id``
  > the session's active run) and confirm it is approved for this session.
  Raw genome sources are handled by ``genomi.parse_source`` before AGI-reading
  operations are invoked.
- **Readiness** — hand back an :class:`ActiveGenomeIndexReader` (the data-access door from
  ``active_genome_index.reader``) only after the readiness gate for the
  requested data class has passed. ``variants_ready`` is admitted; the lifecycle
  exceptions (needs-reparse / schema-too-new) propagate to
  ``call_operation`` which maps them to structured envelopes.

Lives in the operations layer (not ``runtime/context``) so it can raise
``OperationError`` directly without a ``runtime -> operations`` import cycle —
handlers, which already raise ``OperationError``, are the only callers. The pure
data door stays in ``active_genome_index`` so that package keeps no runtime
dependency.

``reference_pending`` is **not** stamped here. The dispatch chokepoint
(``call_operation``) stamps it once, driven by the operation's ``agi_need``
metadata, so no handler has to remember to.
"""

from __future__ import annotations

from pathlib import Path

from ...active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    ActiveGenomeIndexReader,
    open_reader,
)
from ...active_genome_index._agi_readiness import reference_pending as _reference_pending
from ...active_genome_index.revisions import ActiveGenomeIndexArtifactIntegrityError
from ...runtime import context as runtime_context
from ...runtime.paths import expand_user_path
from .errors import JsonObject, OperationError
from .execution import current_execution_context

def _approval_error(action: str) -> OperationError:
    return OperationError(
        "active_genome_index_approval_required",
        (
            f"Explicit user approval is required before {action}. After the user approves "
            "Active Genome Index access for this chat, call active_genome_index.approve_access."
        ),
        details={"next_actions": [{
            "action": "ask_user_for_session_approval",
            "skill": "skills/active-genome-index/SKILL.md",
            "operation": "active_genome_index.approve_access",
        }]},
    )


def _clean_build(value: object) -> str | None:
    build = str(value or "").strip()
    return build if build and build != "auto" else None


def _registered_revision(run: JsonObject) -> JsonObject:
    try:
        return runtime_context.require_registered_agi_revision(run)
    except ActiveGenomeIndexArtifactIntegrityError as exc:
        raise OperationError(
            "active_genome_index_artifact_integrity_failed",
            str(exc),
        ) from exc


def _open_registered_reader(
    run: JsonObject,
    *,
    need: ActiveGenomeIndexNeed,
    genome_build: str | None,
) -> ActiveGenomeIndexReader:
    revision = _registered_revision(run)
    try:
        reader = open_reader(
            Path(str(revision["agi_path"])),
            need=need,
            genome_build=genome_build,
            expected_artifact_sha256=str(revision["agi_artifact_sha256"]),
            expected_snapshot_id=str(revision["agi_snapshot_id"]),
        )
        return _single_sample(reader)
    except ActiveGenomeIndexArtifactIntegrityError as exc:
        raise OperationError(
            "active_genome_index_artifact_integrity_failed",
            str(exc),
        ) from exc


def _index_path_for_run(run: JsonObject, params: JsonObject) -> Path | None:
    stored = run.get("agi_path")
    if stored:
        return expand_user_path(str(stored))
    explicit = params.get("agi_path")
    if explicit not in (None, ""):
        return expand_user_path(str(explicit))
    return None


def _resolved_path(value: object) -> str:
    return str(expand_user_path(str(value)).resolve(strict=False))


def _registered_run_for_agi_path(agi_path: object) -> JsonObject | None:
    target = _resolved_path(agi_path)
    context = runtime_context.load_context()
    registry = runtime_context.load_registry()
    for container in (context.get("agis"), registry.get("agis")):
        if not isinstance(container, dict):
            continue
        for run in container.values():
            if not isinstance(run, dict):
                continue
            candidate_paths = [run.get("agi_path"), run.get("agi_build_path")]
            outputs = run.get("outputs")
            if isinstance(outputs, dict):
                candidate_paths.append(outputs.get("agi_path"))
            if any(
                candidate not in (None, "")
                and _resolved_path(candidate) == target
                for candidate in candidate_paths
            ):
                return run
    return None


def resolve_agi_record(
    params: JsonObject | None = None,
    *,
    agi_id: str | None = None,
    require_approved: bool = False,
) -> JsonObject | None:
    """Resolve the AGI record targeted by params without opening the index.

    Mirrors ``open_agi`` target precedence so side resources (evidence DB,
    matches path, genome build) stay bound to the same run as the reader:
    explicit ``agi_path`` / ``agi_id`` first, then the session/default active
    AGI. When ``require_approved`` is true, unapproved records are hidden.
    """
    params = params or {}
    explicit_path = params.get("agi_path")
    if explicit_path not in (None, "") and not agi_id and not params.get("agi_id"):
        run = _registered_run_for_agi_path(explicit_path)
        if isinstance(run, dict):
            return run if not require_approved or runtime_context.agi_access_approved(run) else None
        if require_approved:
            return None
        return {"agi_path": str(expand_user_path(str(explicit_path)))}

    named = agi_id or params.get("agi_id")
    if named:
        run = runtime_context.find_agi(str(named))
    else:
        run = runtime_context.active_agi_record()
    if not isinstance(run, dict):
        return None
    if require_approved and not runtime_context.agi_access_approved(run):
        return None
    return run


def open_agi(
    *,
    need: ActiveGenomeIndexNeed,
    action: str,
    params: JsonObject | None = None,
    agi_id: str | None = None,
    optional: bool = False,
) -> ActiveGenomeIndexReader | None:
    """Resolve, authorize, and readiness-gate the target AGI, returning an
    :class:`ActiveGenomeIndexReader` bound to it.

    ``need`` selects the readiness gate and (downstream, via ``agi_need``)
    whether the result is stamped ``reference_pending``. ``action`` is the human
    phrase used in the approval error. ``agi_id`` targets a specific named run.
    ``optional=True`` returns ``None`` instead of raising when no approved AGI is
    available — for operations whose AGI use is optional (public-only fallback).
    """
    params = params or {}
    execution_context = current_execution_context()
    read_lease = (
        execution_context.agi_read_lease
        if execution_context is not None
        else None
    )
    if read_lease is not None:
        leased_agi_id = str(read_lease.agi_record.get("agi_id") or "")
        requested_agi_id = str(agi_id or params.get("agi_id") or leased_agi_id)
        if requested_agi_id != leased_agi_id:
            raise OperationError(
                "operation_execution_context_scope_mismatch",
                "The requested Active Genome Index does not match the execution context.",
            )
        if need is not ActiveGenomeIndexNeed.NONE and read_lease.reader.need is not need:
            raise OperationError(
                "operation_execution_context_need_mismatch",
                "The execution context's Active Genome Index reader does not satisfy this operation.",
            )
        return _single_sample(read_lease.reader)
    explicit_path = params.get("agi_path")
    if explicit_path not in (None, "") and not agi_id and not params.get("agi_id"):
        run = _registered_run_for_agi_path(explicit_path)
        if not isinstance(run, dict) or not runtime_context.agi_access_approved(run):
            if optional:
                return None
            raise _approval_error(action)
        registered_path = _index_path_for_run(run, {})
        if registered_path is None:
            if optional:
                return None
            raise OperationError(
                "missing_context",
                f"The selected Active Genome Index has no index path; re-run genomi.parse_source before {action}.",
            )
        revision_run = {**run, "agi_path": str(registered_path)}
        return _open_registered_reader(
            revision_run,
            need=need,
            genome_build=_clean_build(run.get("genome_build")) or _clean_build(params.get("genome_build")),
        )
    named = agi_id or params.get("agi_id")

    if named:
        run = runtime_context.find_agi(str(named))
        if not isinstance(run, dict) or not runtime_context.agi_access_approved(run):
            if optional:
                return None
            raise _approval_error(action)
    else:
        run = runtime_context.active_accessible_agi_record()
        if not isinstance(run, dict):
            if optional:
                return None
            if runtime_context.active_agi_record() is not None:
                # An AGI is selected but not approved for this session.
                raise _approval_error(action)
            raise OperationError(
                "missing_context",
                (
                    f"No approved Active Genome Index is selected for this session. "
                    f"Select or approve one with genomi.parse_source or active_genome_index.approve_access before {action}."
                ),
                details={"next_actions": [
                    {"action": "check_session_selection", "operation": "genomi.describe_context"},
                    {"action": "ask_user_for_genome_source_path", "operation": "genomi.parse_source"},
                ]},
            )

    path = _index_path_for_run(run, params)
    if path is None:
        if optional:
            return None
        raise OperationError(
            "missing_context",
            f"The selected Active Genome Index has no index path; re-run genomi.parse_source before {action}.",
        )

    revision_run = {**run, "agi_path": str(path)}
    return _open_registered_reader(
        revision_run,
        need=need,
        genome_build=_clean_build(run.get("genome_build")),
    )


def _single_sample(reader: ActiveGenomeIndexReader) -> ActiveGenomeIndexReader:
    """Reject cohorts before any handler can choose or pool their genotypes."""
    if reader.readiness.get("agi_sample_count", 1) > 1:
        raise OperationError(
            "out_of_scope_for_input", "Personal findings require a single sample.",
            details={
                "coverage_state": "out_of_scope_for_input",
                "agi_sample_count": reader.readiness["agi_sample_count"],
                "next_actions": [{"action": "request_single_sample_source", "operation": "genomi.parse_source"}],
            },
        )
    return reader


def require_uncapped_callset(reader: ActiveGenomeIndexReader) -> None:
    reader.ensure_ready()
    if reader.readiness.get("agi_record_limit") is not None:
        raise OperationError(
            "active_genome_index_incomplete", "A personal inventory requires an uncapped parse.",
            details={
                "agi_record_limit": reader.readiness["agi_record_limit"],
                "next_actions": [{"action": "parse_complete_source", "operation": "genomi.parse_source"}],
            },
        )


def require_artifact_access(params: JsonObject) -> None:
    """An explicit artifact cannot select a second genome or bypass revocation."""
    from ...runtime.paths import enclosing_project_dir

    for key in ("matches", "db", "shared_db"):
        if not params.get(key):
            continue
        path = _resolved_path(params[key])
        if key != "matches" and enclosing_project_dir(path) is None:
            # Public stores can live outside the Genomi data root. Registered
            # per-genome stores can also have a caller-selected location.
            if not any(
                run.get(field) and _resolved_path(run[field]) == path
                for records in (runtime_context.load_context(), runtime_context.load_registry())
                for run in (records.get("agis") or {}).values() if isinstance(run, dict)
                for field in ("evidence_db", "agi_path", "agi_build_path")
            ):
                continue
        selected = resolve_agi_record(params, require_approved=True)
        field = "matches" if key == "matches" else "evidence_db"
        if not selected or not selected.get(field) or _resolved_path(selected[field]) != path or key == "shared_db":
            raise _approval_error("reading the selected genome's evidence artifacts")


def require_session_access(action: str) -> None:
    """Session-level personal-access gate (no specific run).

    For operations that read a personal *artifact* not tied to one resolved AGI
    — e.g. a ClinVar ``matches`` file — where ``open_agi`` (which resolves and
    authorizes a specific run) does not fit. Raises approval_required unless the
    session has approved Active Genome Index access."""
    if runtime_context.agi_access_approved():
        return
    raise _approval_error(action)


def _resolved_index_path(params: JsonObject | None, *, agi_id: str | None = None) -> Path | None:
    """Post-handler readiness checks require the same access as the read."""
    execution = current_execution_context()
    if execution is not None and execution.agi_read_lease is not None:
        return execution.agi_read_lease.reader.agi_path
    run = resolve_agi_record(params, agi_id=agi_id, require_approved=True)
    if not run:
        return None
    if run.get("agi_build_path"):
        return expand_user_path(str(run["agi_build_path"]))
    return _index_path_for_run(run, {})


def reference_pending_for_call(params: JsonObject | None, *, agi_id: str | None = None) -> bool:
    """Whether this call's AGI is ``variants_ready`` with its reference-block
    tail still appending. The dispatch chokepoint uses this to stamp a
    reference-dependent result ``reference_pending`` once, in one place."""
    try:
        path = _resolved_index_path(params, agi_id=agi_id)
        if path is None:
            return False
        return _reference_pending(path)
    except Exception:
        return False


def reference_state_for_call(params: JsonObject | None, *, agi_id: str | None = None) -> JsonObject | None:
    """The reconciled reference-tail state for this call's AGI, or ``None`` when
    there is no resolvable AGI or its tail is not pending.

    Unlike the bool :func:`reference_pending_for_call`, this reflects whether the
    Phase B worker has *died*: the readiness layer reconciles ``variants_ready``
    against the recorded reference-pass job, so a crashed/stalled pass reports
    ``failed`` here. The chokepoint uses that to tell the host to re-run rather
    than wait — at the exact read that needs the reference surface, so the host
    never has to guess when to poll."""
    try:
        path = _resolved_index_path(params, agi_id=agi_id)
        if path is None:
            return None
        from ...active_genome_index.active_genome_index import active_genome_index_readiness

        readiness = active_genome_index_readiness(path)
    except Exception:
        return None
    if not readiness.get("reference_pending"):
        return None
    return {
        "failed": bool(readiness.get("reference_pass_failed")),
        "note": readiness.get("note"),
        "retry_operation": readiness.get("retry_operation"),
        "reference_pass": readiness.get("reference_pass"),
    }
