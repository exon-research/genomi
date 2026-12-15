"""Publish one successful intake and its scoped access in the calling session."""

from __future__ import annotations

import re
from contextlib import ExitStack
from pathlib import Path

from ...active_genome_index import source_intake
from ...runtime import context as runtime_context
from .coerce import _bool, _optional_int, _optional_path, _remember_source_result, _str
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
    group = params.get("source")
    if isinstance(group, (str, Path)) or group is None:
        source = _optional_path(params, "source")
        if source is None or not (source.is_file() or source_intake.is_genome_bundle_directory(source)):
            raise _unusable_genome_source(source)
        return _parse_and_publish(params, source)

    # Direct CLI and worker calls also need nested validation before path expansion.
    require_params_in_input_schema("genomi.parse_source", params)
    try:
        return _parse_and_publish(params, group)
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


def _parse_and_publish(params: JsonObject, source: Path | JsonObject) -> JsonObject:
    set_default_user = _bool(params, "set_default_user")
    with ExitStack() as publication_scope:
        result = source_intake.parse_source(
            source,
            publication_scope=publication_scope,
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
        result_status = str(result.get("status") or "")
        parse_completed = result_status == "completed"
        if isinstance(source, dict):
            if not parse_completed:
                # Blocked groups have no published revision or access grant.
                return {key: result[key] for key in (
                    "status", "source_format", "reason", "member_index", "next_actions",
                    "missing_libraries", "ask_user", "identity_check", "coverage_state",
                ) if key in result}
            if result.get("source_format") != "multi" or not result.get("source"):
                raise ValueError("missing_multi_source_manifest")
            intake_path = Path(result["source"])
        else:
            intake_path = source
        parsed = _remember_source_result(
            intake_path,
            result,
            status="parsed" if parse_completed else (result_status or "blocked"),
            user_nickname=params.get("user_nickname"),
            set_default_user=set_default_user,
        )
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

    if parse_completed:
        readiness = (parsed.get("active_genome_index") or {}).get("active_genome_index_readiness") or {}
        action = (
            {"action": "parse_complete_source", "operation": "genomi.parse_source"}
            if readiness.get("agi_record_limit") is not None else read_agi_skill_next_action()
        )
        parsed = with_next_action(parsed, action)
    # Fresh homes and an already-selected user are unambiguous and are assigned
    # during intake. Ask only when an existing multi-user registry cannot tell
    # which profile owns this newly parsed genome.
    parsed_context = runtime_context.describe_context() if parse_completed else {}
    if parse_completed and not parsed_context.get("active_user_id"):
        parsed = with_next_action(parsed, assign_profile_next_action(parsed_context["active_agi_id"]))
    if parse_completed:
        # Supplying the source path is the session's approval to read it; the
        # result states that so the host does not approve access a second time.
        parsed["active_genome_index_access"] = parsed_context.get("active_genome_index_access")
    if reference_pending:
        parsed = with_next_action(parsed, reference_pass_next_action(reference_job_id, outputs.get("reference_pass_job_path")))
    return parsed
