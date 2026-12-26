"""Resolve live, session-scoped evidence dependencies for job execution and replay."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from ..active_genome_index.revisions import ActiveGenomeIndexArtifactIntegrityError, revision_fingerprint

JsonObject = dict[str, Any]

_job_revisions: ContextVar[tuple[JsonObject, ...] | None] = ContextVar("job_revisions", default=None)


@contextmanager
def bound_job_revisions(state: JsonObject | None):
    """Constrain live reads even if a selection changes and changes back during a job."""
    if state is None:
        yield
        return
    records = [state, state.get("selected_index"), *state.get("approved_indexes", ())]
    token = _job_revisions.set(tuple(r for r in records if r and r.get("approved")))
    try:
        yield
    finally:
        _job_revisions.reset(token)


def require_job_revision(run: JsonObject) -> None:
    pins = _job_revisions.get()
    if pins is None:
        return
    from ..operations import OperationError
    from . import context as runtime_context

    current = _revision_state(run, runtime_context.load_context())
    if not any(all(pin.get(key) == value for key, value in current.items()) for pin in pins):
        raise OperationError("background_job_context_changed", "The job's approved genome revision changed.")


def _revision_state(run: JsonObject, context: JsonObject) -> JsonObject:
    from . import context as runtime_context

    grant = runtime_context.agi_access_status(run.get("agi_id"), context=context)
    state = {
        "active_agi_id": run.get("agi_id"),
        "approved": grant["approved"],
        "approved_at": grant["approved_at"],
        "agi_snapshot_id": run.get("agi_snapshot_id"),
        "sample_slug": run.get("sample_slug"),
        "agi_path": run.get("agi_path"),
    }
    if grant["approved"] and run.get("agi_snapshot_id"):
        try:
            revision = runtime_context.require_registered_agi_revision(run)
        except ActiveGenomeIndexArtifactIntegrityError:
            state["registration"] = "unavailable"
        else:
            state["agi_artifact_sha256"] = revision["agi_artifact_sha256"]
            identity = revision_fingerprint(Path(revision["agi_path"]))
            state["agi_file_identity"] = list(identity) if identity is not None else None
            state["resources"] = {
                key: str(run[key]) for key in ("evidence_db", "matches", "shared_evidence_db", "reference_fasta")
                if run.get(key)
            }
    return state


def operation_context_fingerprint(operation: str, params: JsonObject) -> JsonObject | None:
    operation, params = _effective_operation(operation, params)
    if not _operation_reads_active_genome_index(operation, params):
        return None
    from .context.storage import context_authority_lock

    with context_authority_lock():
        return _context_state(operation, params)


def _context_state(operation: str, params: JsonObject) -> JsonObject:
    from . import context as runtime_context

    context = runtime_context.load_context()
    run = _target_agi_record(params)
    state = {"context_scope": runtime_context.context_scope(), "active_agi_id": None}
    if isinstance(run, dict):
        state.update(_revision_state(run, context))
    if operation == "rare_variants.screen_secondary_findings" and state.get("approved") and "fastq_pair" in params:
        from ..active_genome_index.paired_windows import file_key, local_pair

        try:
            state["fastq_file_keys"] = [list(file_key(p.stat())) for p in local_pair(params["fastq_pair"])]
        except (ValueError, OSError):
            state["fastq_file_keys"] = []
    if params.get("include_known_active_genome_indexes"):
        state["approved_indexes"] = [
            _revision_state(record, context)
            for record in runtime_context.load_registry()["agis"].values()
            if runtime_context.agi_access_approved(record, context=context)
        ]
    if params.get("agi_id") and operation in {"variant.resolve", "pharmacogenomics.review_medication"}:
        active = runtime_context.active_agi_record(context)
        if active and params.get("include_active_genome_index", operation == "pharmacogenomics.review_medication"):
            state["selected_index"] = _revision_state(active, context)
    return state


def _effective_operation(operation: str, params: JsonObject) -> tuple[str, JsonObject]:
    if operation == "genomi.invoke":
        tool = params.get("tool")
        inner = params.get("params")
        if isinstance(tool, str) and isinstance(inner, dict):
            return tool, dict(inner)
    return operation, params


def requires_single_snapshot(operation: str, params: JsonObject) -> bool:
    # Dispatch scopes the inner call. Intake and revision writers separately
    # verify both the approved parent and the newly published artifact.
    if operation in {
        "genomi.invoke", "genomi.parse_source", "active_genome_index.migrate",
        "active_genome_index.reanalyze", "active_genome_index.restore_backup",
        "active_genome_index.restore_transfer",
    } or params.get("include_known_active_genome_indexes"):
        return False
    if (operation in {"variant.resolve", "pharmacogenomics.review_medication"}
            and params.get("agi_id")
            and params.get("include_active_genome_index", operation == "pharmacogenomics.review_medication")):
        return False
    return _operation_reads_active_genome_index(operation, params)


def _operation_reads_active_genome_index(operation: str, params: JsonObject) -> bool:
    if operation == "active_genome_index.restore_transfer":
        return bool(params.get("replace_agi_snapshot_id"))
    if operation == "genomi.search_indexes":
        return bool(params.get("include_private_metadata"))
    if operation == "genomi.parse_source":
        source = params.get("source")
        return isinstance(source, dict) and bool(source.get("base_agi_snapshot_id"))
    if operation.startswith("research.") and params.get("scope") == "private":
        return True
    if params.get("matches") or params.get("db") or params.get("include_known_active_genome_indexes"):
        return True
    if operation in {"variant.gather_gene_context", "variant.gather_allele_context"}:
        return bool(params.get("agi_id") or params.get("include_active_genome_index", True))
    if operation in {
        "active_genome_index.move_originals",
        "active_genome_index.migrate",
        "active_genome_index.archive_originals",
        "active_genome_index.extract_originals",
        "active_genome_index.verify_integrity",
        "active_genome_index.export_backup",
        "active_genome_index.export_transfer",
        "active_genome_index.inspect_reads",
        "active_genome_index.reanalyze",
        "active_genome_index.summarize",
        "pharmacogenomics.run_pharmcat",
        "pharmacogenomics.preflight_pharmcat",
    }:
        return True
    if operation == "variant.resolve":
        return bool(params.get("agi_id") or params.get("include_known_active_genome_indexes")
                    or params.get("include_active_genome_index", True))
    if operation == "phenotype.plan_risk_investigation":
        return bool(params.get("matches") or params.get("include_active_genome_index"))
    if operation == "pharmacogenomics.review_medication":
        if any(params.get(key) not in (None, "") for key in ("agi_id", "agi_path", "db", "matches")):
            return True
        return bool(params.get("include_active_genome_index", True))
    try:
        from ..operations import get_operation

        registered = get_operation(operation)
    except Exception:
        return False
    return bool(registered.agi_need)


def _target_agi_record(params: JsonObject) -> JsonObject | None:
    from . import context as runtime_context

    source = params.get("source")
    snapshot = (params.get("agi_snapshot_id") or params.get("replace_agi_snapshot_id")
                or (source.get("base_agi_snapshot_id") if isinstance(source, dict) else None))
    if snapshot:
        # Publication may advance the selection. Keep the job bound to the
        # approved input revision through final delivery, including revocation.
        return runtime_context.load_registry().get("agi_revisions", {}).get(str(snapshot))
    from ..operations.registry.agi_access import resolve_agi_record

    return resolve_agi_record(params)
