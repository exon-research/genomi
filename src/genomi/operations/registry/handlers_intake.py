"""Publish one successful intake and its scoped access in the calling session."""

from __future__ import annotations

import re
from contextlib import ExitStack
from pathlib import Path

from ...active_genome_index import source_intake
from ...runtime import context as runtime_context
from .coerce import _bool, _optional_int, _optional_path, _remember_source_result, _str
from ...active_genome_index._agi_readiness import (
    ActiveGenomeIndexNeedsMigration, ActiveGenomeIndexNeedsReparse, ActiveGenomeIndexSchemaTooNew,
)
from .errors import JsonObject, OperationError
from .handlers_admin_next_actions import (
    assign_profile_next_action,
    read_agi_skill_next_action,
    reference_pass_next_action,
    with_next_action,
)
from .validation import require_params_in_input_schema

_GENOME_SOURCE_NAME_SUFFIXES = (
    ".vcf", ".vcf.gz", ".vcf.bgz", ".gvcf", ".gvcf.gz", ".bam", ".cram",
    ".fastq", ".fastq.gz", ".fq.gz", ".genome", ".txt", ".csv", ".tsv", ".zip", ".tar", ".tar.gz", ".tgz",
)
_GENOME_SOURCE_CANDIDATE_LIMIT = 20


def _unusable_genome_source(source: Path | None) -> OperationError:
    """Refuse a source that is not a genome file and list the genome-like files nearby.

    Candidates are chosen by file name only; no file is opened. They let the
    host bind ``source`` to a real path or ask the user instead of retrying an
    invented one.
    """

    if source is None:
        source_state, searched_directory = "not_provided", Path.cwd()
    elif source.is_dir():
        source_state, searched_directory = "is_directory", source
    else:
        source_state = "does_not_exist"
        searched_directory = source.parent if source.parent.is_dir() else Path.cwd()
    searched_directory = searched_directory.resolve()
    try:
        candidates = sorted(
            str(entry)
            for entry in searched_directory.iterdir()
            if entry.is_file()
            and entry.name.lower().endswith(_GENOME_SOURCE_NAME_SUFFIXES)
            and not entry.name.startswith(".")
        )
    except OSError:
        candidates = []
    next_actions: list[JsonObject] = [{"action": "ask_user_for_genome_source_path"}]
    if candidates:
        next_actions.insert(
            0,
            {
                "action": "confirm_candidate_with_user_then_parse",
                "operation": "genomi.parse_source",
                "param": "source",
            },
        )
    return OperationError(
        "invalid_genome_source_path",
        f"Genome source must be an existing genome file; source_state is {source_state}.",
        details={
            "source": str(source) if source is not None else None,
            "source_state": source_state,
            "searched_directory": str(searched_directory),
            "source_candidates": candidates[:_GENOME_SOURCE_CANDIDATE_LIMIT],
            "source_candidates_truncated": len(candidates) > _GENOME_SOURCE_CANDIDATE_LIMIT,
            "next_actions": next_actions,
        },
    )


def _genomi_parse_source(params: JsonObject) -> JsonObject:
    from ...active_genome_index.import_space import SpaceLimit
    try:
        return _parse_request(params)
    except SpaceLimit as exc:
        raise OperationError("insufficient_import_space", "Import workspace limit reached.", details={
            **exc.details, "next_actions": [{"action": "retry_import", "operation": "genomi.parse_source"}],
        }) from None


def _parse_request(params: JsonObject) -> JsonObject:
    from ...active_genome_index.import_space import SpaceLimit
    mode = params.get("storage_mode", "compact")
    if mode not in ("compact", "complete") or (mode == "complete" and params.get("max_records") is not None):
        raise OperationError("invalid_params", "Select compact or an uncapped complete import.")
    group = params.get("source")
    if isinstance(group, (str, Path)) or group is None:
        source = _optional_path(params, "source")
        if source is None or not (source.is_file() or source_intake.is_genome_bundle_directory(source)):
            raise _unusable_genome_source(source)
        if mode == "compact":
            return _parse_and_publish(params, source)
        try:
            return _parse_and_publish(params, source)
        except (OperationError, SpaceLimit):
            raise
        except (OSError, ValueError) as exc:
            from .handlers_preservation import preservation_error
            raise preservation_error(exc) from None

    # Direct CLI and worker calls also need nested validation before path expansion.
    require_params_in_input_schema("genomi.parse_source", params)
    try:
        return _parse_and_publish(params, group)
    except (SpaceLimit, ActiveGenomeIndexNeedsMigration, ActiveGenomeIndexNeedsReparse, ActiveGenomeIndexSchemaTooNew):
        raise
    except Exception as exc:
        # File readers and external callers can put sample names and paths into
        # their exceptions. Only pass typed intake reasons across the worker boundary.
        reason = str(exc) if isinstance(exc, ValueError) else ""
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,95}", reason):
            reason = "multi_source_intake_failed"
        details: JsonObject = {"reason": reason}
        if reason == "sample_identity_confirmation_required":
            details["next_actions"] = [{"action": "ask_user_to_confirm_same_sample", "param": "source.confirm_same_sample"}]
        raise OperationError(
            "invalid_genome_source_group", "Unable to import the genome files.", details=details,
        ) from None


def _keep_journal_of_earlier_index(parsed: JsonObject, intake_path: Path, base: JsonObject | None) -> None:
    """Bring the notes about this person's earlier index into the journal of the index just parsed.

    The earlier index is the one this parse extended, or one the same source path
    produced before the file changed. Its notes follow only when the same profile
    owns both and this session approved the earlier index: a path alone does not
    say whose genome a file holds. Each note keeps the snapshot it was written
    against, so the journal lists it for review.
    """
    import sqlite3

    from ...capabilities.journal import journal
    from ...runtime.context.agi_inference import _resolved_intake_source_path

    published = parsed.get("active_genome_index") or {}
    registry = runtime_context.load_registry()
    genome = registry["agis"].get(published.get("agi_id"))
    if not genome or not genome.get("agi_snapshot_id") or genome["agi_snapshot_id"] != published.get("agi_snapshot_id"):
        return
    destination = (genome["agi_id"], genome["agi_snapshot_id"])

    def owners(agi_id: object) -> set[str]:
        return {
            str(user.get("user_id"))
            for user in registry.get("users", {}).values()
            if isinstance(user, dict) and agi_id in (user.get("agi_ids") or ())
        }

    same_source = _resolved_intake_source_path(intake_path)
    kept = 0
    for earlier in registry.get("agis", {}).values():
        if (
            not isinstance(earlier, dict)
            or earlier.get("agi_id") == genome.get("agi_id")
            or not earlier.get("project_dir")
            or not owners(earlier.get("agi_id")) & owners(genome.get("agi_id"))
        ):
            continue
        extended = base is not None and earlier.get("agi_id") == base.get("agi_id")
        same_path = bool(earlier.get("agi_intake_source_path")) and (
            _resolved_intake_source_path(earlier["agi_intake_source_path"]) == same_source
        )
        if not extended and not same_path:
            continue
        if not runtime_context.agi_access_approved(earlier):
            try:
                kept_apart = journal.genome_journal_entry_count(Path(earlier["project_dir"]), str(earlier["agi_id"]))
            except (journal.JournalError, sqlite3.Error, OSError):
                kept_apart = 1  # A journal that does not open here may still hold entries.
            if kept_apart:
                parsed.setdefault("warnings", []).append({
                    "code": "earlier_index_journal_not_kept:ask_user_to_approve_earlier_index_then_parse_again",
                    "earlier_agi_id": earlier["agi_id"],
                })
            continue
        try:
            carried = journal.carry_replaced_genome_records(
                Path(earlier["project_dir"]), str(earlier["agi_id"]), destination=destination,
            )
        except (journal.JournalError, sqlite3.Error, OSError):
            parsed.setdefault("warnings", []).append({
                "code": "earlier_index_journal_not_kept:read_it_by_selecting_the_earlier_index",
                "earlier_agi_id": earlier["agi_id"],
            })
            continue
        kept += carried["journal_entries_kept_from_replaced_index"]
    if kept:
        parsed["journal_entries_kept_from_earlier_index"] = kept


def _parse_and_publish(params: JsonObject, source: Path | JsonObject) -> JsonObject:
    from ...runtime.context.agi_preservation import prepare_retention, preservation_receipt
    set_default_user = _bool(params, "set_default_user")
    nickname = params.get("user_nickname")
    with ExitStack() as publication_scope:
        base = None
        if isinstance(source, dict) and "base_agi_snapshot_id" in source:
            from ...active_genome_index.source_intake.extension import authorize_base
            base = authorize_base(source["base_agi_snapshot_id"], nickname=nickname)
            nickname = base["owner_nickname"]
        retain = prepare_retention(source, publication_scope, nickname) if params.get("storage_mode") == "complete" else None
        result = source_intake.parse_source(
            source,
            publication_scope=publication_scope,
            limit_workspace_to_input=_bool(params, "limit_workspace_to_input"),
            evidence_db=_optional_path(params, "db"),
            source_evidence_db=_optional_path(params, "source_evidence_db"),
            shared_evidence_db=_optional_path(params, "shared_db"),
            reference_fasta=_optional_path(params, "reference_fasta"),
            auto_reference_fasta=_bool(params, "auto_reference_fasta", True),
            genome_build=_str(params, "genome_build", "auto"),
            force=_bool(params, "force"),
            max_records=params.get("max_records"),
            parallel_workers=_optional_int(params, "parallel_workers"),
        )
        if result.get("status") != "completed":
            # No revision exists for this attempt. Never bind an existing
            # snapshot at the same path to a blocked import or a new session.
            return _blocked_intake(result)
        if isinstance(source, dict):
            if result.get("source_format") != "multi" or not result.get("source"):
                raise ValueError("missing_multi_source_manifest")
            intake_path = Path(result["source"])
        else:
            intake_path = source
        from ...active_genome_index.import_space import finish_workspace
        finish_workspace()
        seal = retain(result) if retain else None
        parsed = _remember_source_result(
            intake_path,
            result,
            user_nickname=nickname,
            set_default_user=set_default_user,
            archive_seal=seal,
        )
        peak = finish_workspace()
        if peak is not None and "storage" in parsed:
            parsed["storage"]["workspace_peak_bytes"] = peak
        parsed["preservation"] = preservation_receipt(parsed.get("active_genome_index") or {}, seal)
        _keep_journal_of_earlier_index(parsed, intake_path, base)
    build_status = ""
    steps = result.get("steps")
    if isinstance(steps, list) and steps and isinstance(steps[0], dict):
        step_result = steps[0].get("result")
        if isinstance(step_result, dict):
            build_status = str(step_result.get("status") or "")
    outputs_value = result.get("outputs")
    outputs: JsonObject = outputs_value if isinstance(outputs_value, dict) else {}
    reference_job_id = outputs.get("reference_pass_job_id")
    reference_pending = build_status == "variants_ready" or bool(reference_job_id)

    readiness = (parsed.get("active_genome_index") or {}).get("active_genome_index_readiness") or {}
    action = (
        {"action": "parse_complete_source", "operation": "genomi.parse_source"}
        if readiness.get("agi_record_limit") is not None else read_agi_skill_next_action()
    )
    parsed = with_next_action(parsed, action)
    # Fresh homes and an already-selected user are unambiguous and are assigned
    # during intake. Ask only when an existing multi-user registry cannot tell
    # which profile owns this newly parsed genome.
    parsed_context = runtime_context.describe_context()
    if not parsed_context.get("active_user_id"):
        parsed = with_next_action(parsed, assign_profile_next_action(parsed_context["active_agi_id"]))
    parsed["active_genome_index_access"] = parsed_context.get("active_genome_index_access")
    if readiness.get("complete"):
        reference_pending = False
    if readiness.get("complete") and readiness.get("agi_record_limit") is None:
        from ...runtime.context.agi_originals import placement_action
        snapshot = (parsed.get("active_genome_index") or {}).get("agi_snapshot_id")
        placement = placement_action(snapshot) if snapshot else None
        if placement:
            parsed = with_next_action(parsed, placement)
    if reference_pending:
        parsed = with_next_action(parsed, reference_pass_next_action(reference_job_id, outputs.get("reference_pass_job_path")))
    return parsed


def _blocked_intake(result: JsonObject) -> JsonObject:
    fields = ("status", "source_format", "source_kind", "reason", "member_index",
              "next_actions", "missing_libraries", "library_install_request",
              "ask_user", "identity_check", "coverage_state", "genome_build")
    blocked = {key: result[key] for key in fields if key in result}
    steps = []
    for step in result.get("steps", ()):
        details = step.get("result") or {}
        if details.get("status"):
            steps.append({"name": step.get("name"), "result": {k: details[k] for k in fields if k in details}})
    if steps:
        blocked["steps"] = steps
    return blocked
