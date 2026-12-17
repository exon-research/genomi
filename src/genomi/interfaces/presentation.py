"""Single-shape presentation for tool results.

There is exactly one rendered shape per operation. The shape:

  - leads with `headline` (one-line verdict) and `evidence_envelope` so a
    host agent sees the answer-readiness immediately
  - preserves the work-trace (steps, coverage, observations, source-level
    lists, warnings) so the agent can judge what the tool actually did
  - prunes pure noise — empty arrays, false-defaulted booleans, long-form
    prose reasons, duplicated schema strings, local filesystem paths
  - has no `disclosure` block: there is nothing to expand into.

A debug-only `--debug-raw` flag on the CLI dumps the uncompacted result
dict; that path is not exposed via MCP.
"""

from __future__ import annotations

import re
from typing import Any

from ..capabilities.clinvar.inventory import inventory_table
from .evidence_projection import project_evidence

JsonObject = dict[str, Any]

MAX_LIST_ITEMS = 25
# Names and identifiers nested inside a record (cohorts, record ids, gene symbols).
MAX_SCALAR_LIST_ITEMS = 200
# Depth of a list held directly by the result (1) or by one of its top-level objects (2).
_RECORD_LIST_DEPTH = 2
CLINVAR_SCAN_TABLE_ROWS = 72
MAX_GENOMILAB_NESTING = 32
_EMBEDDED_LOCAL_PATH_RE = re.compile(
    r"(?P<prefix>^|[\s=([{'\"`])"
    r"(?P<path>\$GENOMI_HOME/[^\s,;)'\"`]+|~/[^\s,;)'\"`]+|/(?=[^/\s,;)'\"`]+/)[^\s,;)'\"`]+)"
)


def present_result(operation: str, result: JsonObject) -> JsonObject:
    presented = _present_operation(operation, result)
    for key in ("coverage_state", "reference_pending", "reference_pass", "reference_pending_failed", "reference_pending_note",
                "retry_operation", "ask_user", "defaults_applied"):
        if key in result and key not in presented:
            presented[key] = _compact_generic_value(result[key])
    return presented


def _present_operation(operation: str, result: JsonObject) -> JsonObject:
    dispatched_tool = result.get("dispatched_tool") if operation == "genomi.invoke" else None
    if isinstance(dispatched_tool, str):
        # A dispatched capability result is presented as that capability's own
        # operation, so it reads the same through genomi.invoke as when called directly.
        presented = present_result(
            dispatched_tool, {key: value for key, value in result.items() if key != "dispatched_tool"}
        )
        return {**presented, "dispatched_tool": dispatched_tool}
    if operation == "genomi.check_background_job" and isinstance(result.get("operation_result"), dict):
        # The finished job's result was presented as its own operation; it is
        # attached as delivered rather than compacted a second time.
        presented = _present_generic(operation, {key: value for key, value in result.items() if key != "operation_result"})
        return {**presented, "operation_result": result["operation_result"]}
    if operation.startswith("genomilab."):
        return _present_genomilab(operation, result)
    if operation == "genomi.list_resources" and set(result) == {"toolset_disclosure"}:
        # Static catalog schemas contain meaningful false flags, empty lists
        # and parameter names such as db and output. Preserve the MCP contract.
        return result
    if operation == "genomi.parse_source":
        return _present_active_genome_index_parse(result)
    if operation == "decode.build_dashboard_evidence":
        return _present_decode_build_dashboard_evidence(result)
    if operation == "decode.render_dashboard":
        return _present_decode_dashboard(result)
    if operation == "pharmacogenomics.review_medication":
        return _present_pgx_medication_review(result)
    if operation == "phenotype.plan_risk_investigation":
        return _present_risk_investigation(result)
    if operation == "clinvar.scan_candidates":
        return _present_clinvar_scan(result)
    if operation == "health_markers.scan_markers":
        return _present_health_marker_scan(result)
    if operation == "genomi.describe_context":
        return _present_describe_context(result)
    return _present_generic(operation, result)


def present_error(payload: JsonObject) -> JsonObject:
    """Present an operation error in the same order as a result.

    The headline and compact envelope lead, then the facts that correct the
    call. Those facts keep paths as given: a candidate source path or a skill
    document is exactly what the host needs to act on.
    """

    body = dict(payload)
    envelope = _compact_envelope(body.pop("evidence_envelope", None))
    if not envelope:
        return body
    return {"headline": envelope.get("headline"), "evidence_envelope": envelope, **body}


# --- specialized presenters -----------------------------------------------


def _present_genomilab(operation: str, result: JsonObject) -> JsonObject:
    """Preserve GenomiLab's typed agent contract without exposing onboarding data.

    Generic presentation deliberately limits depth and drops keys such as
    ``workspace`` because they usually identify host filesystem locations.
    GenomiLab uses that name for a domain read model, and its executable
    capability contracts are necessarily deeper than the generic limit.  Keep
    the generic policy unchanged and apply a narrowly scoped, recursively
    redacted projection here instead.
    """

    if operation == "genomilab.open_workspace":
        return _present_genomilab_workspace(result)
    if operation == "genomilab.prepare_authorization":
        return _present_genomilab_authorization(result)
    if operation == "genomilab.record_patient_observations":
        return _present_genomilab_observations(result)
    if operation == "genomilab.inspect_investigation":
        return _present_genomilab_investigation(result)
    compact = _compact_genomilab_value(result)
    return compact if isinstance(compact, dict) else {"result": compact}


def _present_genomilab_workspace(result: JsonObject) -> JsonObject:
    compact = _compact_genomilab_value(
        {key: value for key, value in result.items() if key != "workspace"}
    )
    payload = compact if isinstance(compact, dict) else {}
    workspace = result.get("workspace")
    payload["workspace"] = (
        _genomilab_workspace_summary(workspace)
        if isinstance(workspace, dict)
        else None
    )
    return payload


def _present_genomilab_authorization(result: JsonObject) -> JsonObject:
    """Return only what the host needs while the patient reviews in the portal."""

    compact = _compact_genomilab_value(
        _select(result, ("status", "next_action", "portal"))
    )
    return compact if isinstance(compact, dict) else {}


def _present_genomilab_observations(result: JsonObject) -> JsonObject:
    compact = _compact_genomilab_value(result)
    if not isinstance(compact, dict):
        return {}
    authorization = result.get("authorization")
    if isinstance(authorization, dict):
        compact_authorization = _compact_genomilab_value(
            _select(authorization, ("status", "next_action"))
        )
        compact["authorization"] = (
            compact_authorization
            if isinstance(compact_authorization, dict)
            else {}
        )
    return compact


def _present_genomilab_investigation(result: JsonObject) -> JsonObject:
    investigation = result.get("investigation")
    approved = (
        isinstance(investigation, dict)
        and investigation.get("private_context_status") == "approved_for_session"
        and investigation.get("state_visibility")
        == "authorized_for_current_agent_session"
    )
    if approved:
        compact = _compact_genomilab_value(result)
        return compact if isinstance(compact, dict) else {}

    payload: JsonObject = {
        key: result.get(key)
        for key in ("status", "code", "message", "next_actions")
        if key in result
    }
    if isinstance(investigation, dict):
        payload["investigation"] = _genomilab_investigation_summary(investigation)
    compact = _compact_genomilab_value(payload)
    return compact if isinstance(compact, dict) else {}


def _genomilab_workspace_summary(workspace: JsonObject) -> JsonObject:
    onboarding = (
        workspace.get("profile_onboarding")
        if isinstance(workspace.get("profile_onboarding"), dict)
        else None
    )
    profile = (
        workspace.get("profile")
        if isinstance(workspace.get("profile"), dict)
        else None
    )
    genome = (
        workspace.get("active_genome_index")
        if isinstance(workspace.get("active_genome_index"), dict)
        else (
            profile.get("genome")
            if isinstance(profile, dict) and isinstance(profile.get("genome"), dict)
            else None
        )
    )
    investigations = workspace.get("investigations")
    summary: JsonObject = {}
    if workspace.get("workspace_id") is not None:
        summary["workspace_id"] = _compact_scalar_value(
            workspace.get("workspace_id")
        )
    if isinstance(onboarding, dict):
        summary["profile_onboarding"] = _select(
            onboarding,
            (
                "observation_count",
                "source_artifact_count",
                "specimen_count",
                "assay_count",
            ),
        )
    elif isinstance(profile, dict):
        summary["profile_onboarding"] = {
            "observation_count": _list_count(profile.get("observations")),
            "source_artifact_count": _list_count(profile.get("source_artifacts")),
            "specimen_count": _list_count(profile.get("specimens")),
            "assay_count": _list_count(profile.get("assays")),
        }
    if isinstance(genome, dict):
        summary["active_genome_index"] = {"readiness": genome.get("readiness")}
    summary["investigations"] = [
        _genomilab_investigation_summary(item)
        for item in (investigations if isinstance(investigations, list) else [])
        if isinstance(item, dict)
    ]
    return summary


def _genomilab_investigation_summary(investigation: JsonObject) -> JsonObject:
    summary: JsonObject = {
        "investigation_id": investigation.get("investigation_id"),
        "status": investigation.get("status"),
        "private_context_status": investigation.get("private_context_status"),
        "state_visibility": investigation.get("state_visibility"),
    }
    if "patient_molecular_snapshot_id" in investigation:
        summary["private_context_present"] = bool(
            investigation.get("patient_molecular_snapshot_id")
        )
    specialist_board = investigation.get("specialist_board")
    if isinstance(specialist_board, dict):
        summary["specialist_board"] = _genomilab_specialist_board_summary(
            specialist_board
        )
    compact = _compact_genomilab_value(_drop_none(summary))
    return compact if isinstance(compact, dict) else {}


def _genomilab_specialist_board_summary(board: JsonObject) -> JsonObject:
    chair = board.get("chair")
    members = board.get("members")
    if not isinstance(members, list):
        return _drop_none(
            {
                "status": board.get("status"),
                "member_count": board.get("member_count"),
                "chair": (
                    _select(chair, ("role", "responsibility"))
                    if isinstance(chair, dict)
                    else None
                ),
            }
        )
    return {
        "status": board.get("status"),
        "execution_owner": board.get("execution_owner"),
        "chair": (
            _select(chair, ("role", "responsibility"))
            if isinstance(chair, dict)
            else None
        ),
        "members": [
            _select(
                member,
                ("specialist_id", "role", "task", "status", "current_work"),
            )
            for member in members
            if isinstance(member, dict)
        ],
    }


def _list_count(value: object) -> int:
    return len(value) if isinstance(value, list) else 0


def _compact_genomilab_value(value: object, *, depth: int = 0) -> object:
    """Recursively retain typed Lab state while applying ordinary redaction."""

    if depth > MAX_GENOMILAB_NESTING and isinstance(value, (dict, list)):
        return "[omitted_nested_value]"
    if isinstance(value, dict):
        return {
            str(key): _compact_genomilab_value(item, depth=depth + 1)
            for key, item in value.items()
            if not _omit_key(str(key))
        }
    if isinstance(value, list):
        return [
            _compact_genomilab_value(item, depth=depth + 1) for item in value
        ]
    return _compact_scalar_value(value)


def _present_active_genome_index_parse(result: JsonObject) -> JsonObject:
    active = _compact_active_index(result.get("active_genome_index"))
    multi = result.get("source_format") == "multi"
    steps = []
    for step in result.get("steps") or []:
        compact_step = _select(step, ("name", "status", "reason"))
        step_result = step.get("result")
        if isinstance(step_result, dict):
            compact_step["result"] = _select(
                step_result,
                ("status", "stats", "schema_version", "include_reference", "header", "missing_libraries", "message"),
            )
            if multi:
                compact_step["result"].pop("header", None)
                compact_step["result"].pop("message", None)
        steps.append(compact_step)
    payload: JsonObject = {
        "status": result.get("status"),
        "message": result.get("message"),
        "workflow_area": result.get("workflow_area"),
        "reason": result.get("reason"),
        "member_index": result.get("member_index"),
        "identity_check": result.get("identity_check"),
        "read_panel_state": result.get("read_panel_state"),
        "storage": result.get("storage"),
        "preservation": result.get("preservation"),
        "agi_parent_snapshot_id": result.get("agi_parent_snapshot_id"),
        "inherited_member_count": result.get("inherited_member_count"),
        "members": result.get("members"),
        "source_format": result.get("source_format"),
        "provider": result.get("provider"),
        "source_kind": result.get("source_kind"),
        "annotation_scope": result.get("annotation_scope"),
        "sample_slug": result.get("sample_slug"),
        "genome_build": result.get("genome_build"),
        "missing_libraries": result.get("missing_libraries"),
        "defaults_applied": result.get("defaults_applied"),
        "active_genome_index": active,
        "active_genome_index_access": _select(
            result.get("active_genome_index_access"), ("approved", "scope", "reason")
        )
        or None,
        "steps": steps,
        "warnings": result.get("warnings") or [],
        "next_actions": _compact_generic_value(result.get("next_actions")),
    }
    return _drop_none(payload)


def _present_decode_dashboard(result: JsonObject) -> JsonObject:
    envelope = _compact_envelope(result.get("evidence_envelope"))
    payload: JsonObject = {}
    headline = envelope.get("headline") if isinstance(envelope, dict) else None
    if headline:
        payload["headline"] = headline
    if envelope:
        payload["evidence_envelope"] = envelope
    serve = result.get("serve") if isinstance(result.get("serve"), dict) else {}
    payload.update({
        "status": result.get("status"),
        "dashboard_path": result.get("dashboard_path"),
        "panels_rendered": result.get("panels_rendered"),
        "panels_empty": result.get("panels_empty"),
        "evidence_build": _compact_decode_evidence_build(result.get("evidence_build")),
        "serve": _select(serve, ("status", "directory", "filename", "port", "url", "command", "pid", "http_status", "error")),
        "defaults_applied": result.get("defaults_applied"),
    })
    return _drop_none(payload)


def _compact_decode_evidence_build(value: Any) -> JsonObject | None:
    if not isinstance(value, dict):
        return None
    return _drop_none(
        {
            "panels_ready": value.get("panels_ready"),
            "panels_empty": value.get("panels_empty"),
            "panels_blocked": value.get("panels_blocked"),
            "panels_running": value.get("panels_running"),
            "panels_failed": value.get("panels_failed"),
            "panel_states": _panel_states(value.get("panel_states")),
        }
    )


def _panel_states(value: Any) -> list[Any] | None:
    # Every panel's state is delivered: a capped list would drop the reason a
    # panel is empty.
    return [_compact_generic_value(state) for state in value] if isinstance(value, list) else None


def _present_decode_build_dashboard_evidence(result: JsonObject) -> JsonObject:
    envelope = _compact_envelope(result.get("evidence_envelope"))
    payload: JsonObject = {}
    headline = envelope.get("headline") if isinstance(envelope, dict) else None
    if headline:
        payload["headline"] = headline
    if envelope:
        payload["evidence_envelope"] = envelope
    payload.update({
        "status": result.get("status"),
        "panels_requested": result.get("panels_requested"),
        "panels_ready": result.get("panels_ready"),
        "panels_empty": result.get("panels_empty"),
        "panels_blocked": result.get("panels_blocked"),
        "panels_running": result.get("panels_running"),
        "panels_failed": result.get("panels_failed"),
        "panel_states": _panel_states(result.get("panel_states")),
        "defaults_applied": result.get("defaults_applied"),
    })
    return _drop_none(payload)


def _present_pgx_medication_review(result: JsonObject) -> JsonObject:
    sample_evidence = result.get("sample_evidence") if isinstance(result.get("sample_evidence"), dict) else {}
    public_evidence = result.get("public_evidence") if isinstance(result.get("public_evidence"), dict) else {}
    target_inventory = result.get("target_inventory") if isinstance(result.get("target_inventory"), dict) else {}
    answer_support = result.get("answer_support") if isinstance(result.get("answer_support"), dict) else {}
    envelope = _compact_envelope(result.get("evidence_envelope"))
    payload: JsonObject = {}
    headline = envelope.get("headline") if isinstance(envelope, dict) else None
    if headline:
        payload["headline"] = headline
    if envelope:
        payload["evidence_envelope"] = envelope
    payload.update({
        "status": result.get("status"),
        "query": result.get("query"),
        "defaults_applied": result.get("defaults_applied"),
        "evidence_state": _compact_generic_value(result.get("evidence_state")),
        "interpretation_readiness": _compact_generic_value(result.get("interpretation_readiness")),
        "target_inventory": _select(
            target_inventory,
            (
                "drug",
                "selected_gene",
                "rsid_targets",
                "pharmacogene_targets",
                "implemented_marker_definition_genes",
                "genotype_support_loci",
                "public_evidence_count",
                "active_genome_index",
            ),
        ),
        "public_evidence": _compact_public_evidence(public_evidence),
        "sample_evidence": _compact_sample_evidence(sample_evidence),
        "medication_review_matrix": _compact_pgx_matrix(result.get("medication_review_matrix")),
        "answer_support": _compact_answer_support(answer_support),
        "unanswered_answer_components": result.get("unanswered_answer_components") or [],
    })
    return _drop_none(payload)


def _present_risk_investigation(result: JsonObject) -> JsonObject:
    evidence = result.get("evidence_view") if isinstance(result.get("evidence_view"), dict) else {}
    source_plan = result.get("source_plan") if isinstance(result.get("source_plan"), dict) else {}
    active_evidence = (
        result.get("active_genome_index_evidence")
        if isinstance(result.get("active_genome_index_evidence"), dict)
        else {}
    )
    envelope = _compact_envelope(result.get("evidence_envelope"))
    payload: JsonObject = {}
    headline = envelope.get("headline") if isinstance(envelope, dict) else None
    if headline:
        payload["headline"] = headline
    if envelope:
        payload["evidence_envelope"] = envelope
    payload.update({
        "status": result.get("status"),
        "context_scope": result.get("context_scope"),
        "target": result.get("target"),
        "defaults_applied": result.get("defaults_applied"),
        "source_plan": _compact_risk_source_plan(source_plan),
        "stored_research_summary": (
            (result.get("stored_research") or {}).get("summary")
            if isinstance(result.get("stored_research"), dict)
            else None
        ),
        "gene_context_summary": (
            (result.get("gene_context") or {}).get("summary")
            if isinstance(result.get("gene_context"), dict)
            else None
        ),
        "active_genome_index_evidence": _compact_active_risk_evidence(active_evidence),
        "review_target_summary": _compact_review_target_summary(
            evidence.get("coverage") if isinstance(evidence, dict) else {}
        ),
        "evidence_view": _compact_evidence_view(evidence),
        "next_actions": result.get("next_actions"),
        "warnings": result.get("warnings") or [],
    })
    return _drop_none(payload)


def _present_generic(operation: str, result: JsonObject) -> JsonObject:
    projected = project_evidence(operation, result)
    # Publication paging already bounds these records. Preserve every notice
    # and abstract section, even when the source links many related papers.
    if operation == "research.inspect_publications" and "publications" in projected:
        records = projected.pop("publications")
        body = _compact_generic_value(projected)
        body["publications"] = [_compact_generic_value(record) for record in records]
    else:
        body = _compact_generic_value(projected)
    if not isinstance(body, dict):
        return {"result": body}
    envelope = _compact_envelope(result.get("evidence_envelope")) if isinstance(result, dict) else None
    headline = envelope.get("headline") if isinstance(envelope, dict) else None
    ordered: JsonObject = {}
    if headline:
        ordered["headline"] = headline
    if envelope:
        ordered["evidence_envelope"] = envelope
    if operation == "rare_variants.screen_secondary_findings" and "sensitivity" in projected:
        # Each profile owns a bounded gene table, even when nested below a comparison.
        profiles = projected["sensitivity"]["profiles"]
        body["sensitivity"]["profiles"] = [_compact_generic_value(p) for p in profiles]
    if operation == "genomi.list_resources":
        # Workers persist sorted JSON. Restore discovery before the inventory.
        for key in ("context_policy", "toolset_disclosure"):
            if key in body:
                ordered[key] = body.pop(key)
    # The library inventory (genomi.check_libraries) keeps one compact row per
    # library: a capped inventory cannot say what is installed.
    libs = result.get("libraries") if isinstance(result, dict) else None
    if operation == "genomi.check_libraries" and isinstance(libs, list):
        body["libraries"] = [
            _select(item, ("library", "title", "installed", "status", "size_class")
                    + (() if item.get("installed") else ("install_command",)))
            for item in libs if isinstance(item, dict)
        ]
    _present_candidate_ranking_once(body)
    for key, value in body.items():
        ordered[key] = value
    return ordered


def _present_candidate_ranking_once(body: JsonObject) -> None:
    """Keep one copy of a candidate ranking: ``candidate_matrix``.

    A candidate-evidence result carries the same rows as ``rankings``, as
    ``top_observed`` (the rank-1 row, which ``top_observed_candidate`` names),
    as ``source_local_ordering.ordered_candidates``, inside ``decision_evidence``
    and inside ``evidence_view``. The repeats multiply the result size without
    adding evidence, so the matrix states each candidate's row once and the
    other views name the candidate and keep only what they add.
    """

    matrix = body.get("candidate_matrix")
    if not isinstance(matrix, list):
        return
    rows = {str(row.get("candidate_id")): row for row in matrix if isinstance(row, dict)}
    view = body.get("evidence_view")
    if isinstance(view, dict):
        for key in ("agent_decision_required", "source_coverage"):
            if key in view and key not in body:
                body[key] = view[key]
        del body["evidence_view"]
    rankings = body.get("rankings")
    if isinstance(rankings, list) and len(rankings) == len(matrix) and all(
        isinstance(entry, dict) and isinstance(row, dict)
        and entry.get("candidate_id") == row.get("candidate_id")
        and all(k in row and row[k] == value for k, value in entry.items())
        for entry, row in zip(rankings, matrix)
    ):
        del body["rankings"]
    top = body.get("top_observed")
    if isinstance(top, dict) and str(top.get("candidate_id")) in rows:
        del body["top_observed"]
    ordering = body.get("source_local_ordering")
    if isinstance(ordering, dict) and isinstance(ordering.get("ordered_candidates"), list):
        ordering["ordered_candidates"] = [
            candidate.get("candidate_id") if isinstance(candidate, dict) else candidate
            for candidate in ordering["ordered_candidates"]
        ]
    decision = body.get("decision_evidence")
    if isinstance(decision, dict) and isinstance(decision.get("ranked_candidate_evidence"), list):
        ranked = [
            _fields_beyond_matrix_row(entry, rows) for entry in decision["ranked_candidate_evidence"] if isinstance(entry, dict)
        ]
        decision["ranked_candidate_evidence"] = ranked
        top_evidence = decision.get("top_observed_evidence")
        if isinstance(top_evidence, dict) and any(entry.get("candidate") == top_evidence.get("candidate") for entry in ranked):
            del decision["top_observed_evidence"]


def _fields_beyond_matrix_row(entry: JsonObject, rows: dict[str, JsonObject]) -> JsonObject:
    """A decision-evidence entry without the fields its candidate's matrix row already states."""

    row = rows.get(str(entry.get("candidate")))
    if row is None:
        return entry
    return {key: value for key, value in entry.items() if key not in row or row[key] != value}


def _present_clinvar_scan(result: JsonObject) -> JsonObject:
    if "candidates_by_evidence_group" not in result:
        return _present_generic("clinvar.scan_candidates", result)
    payload = _select(result, ("evidence_envelope", "defaults_applied", "selection", "rule_set_version", "next_actions"))
    payload.update(inventory_table(result, row_budget=CLINVAR_SCAN_TABLE_ROWS))
    # The groups have already been bounded, including single-group deep dives.
    groups = payload.pop("candidates_by_evidence_group")
    presented = _present_generic("clinvar.scan_candidates", payload)
    presented["candidates_by_evidence_group"] = groups
    return presented


def _present_describe_context(result: JsonObject) -> JsonObject:
    """Live session state only.

    The selection, access, and digitization rules are static startup guidance
    in the root skill; restating them in every context read buries the few
    fields that change. Unset fields are left out.
    """

    live = {
        key: value
        for key, value in result.items()
        if key not in {"selection_contract", "context_axes", "digitization_contract"}
    }
    if isinstance(live.get("context_policy"), dict):
        live["context_policy"] = _select(live["context_policy"], ("mode", "implicit_artifact_selection"))
    if isinstance(live.get("active_genome_index_registry"), dict):
        live["active_genome_index_registry"] = {
            key: value for key, value in live["active_genome_index_registry"].items() if key != "resume_requires"
        }
    live["active_genome_index"] = _compact_active_index(live.get("active_genome_index"))
    # The selected rows are already present in full above the alternative choices.
    for collection, key, selected in (("users", "user_id", "active_user_id"), ("session_agis", "agi_id", "active_agi_id")):
        live[collection] = [row for row in live.get(collection, []) if row.get(key) != live.get(selected)]
    presented = _present_generic("genomi.describe_context", live)
    return {key: value for key, value in presented.items() if value not in (None, [], {})}


def _present_health_marker_scan(result: JsonObject) -> JsonObject:
    """Generic presentation plus every marker call and evidence record.

    The marker table is small and bounded by curation, and each row is the
    answer for one marker, so no row is dropped by the list cap.
    """

    presented = _present_generic("health_markers.scan_markers", result)
    for key in ("marker_calls", "marker_evidence", "clinical_measurements"):
        if isinstance(result.get(key), list):
            presented[key] = result[key]
    return presented


# --- compaction helpers ---------------------------------------------------

def _compact_envelope(envelope: object) -> JsonObject | None:
    if not isinstance(envelope, dict):
        return None
    order = (
        "operation",
        "headline",
        "finding_state",
        "answer_readiness",
        "guidance",
        "negative_inference",
        "next_actions",
        "personal_context",
        "coverage",
        "observations",
        "query_scope",
        "notes",
    )
    ordered: JsonObject = {}
    for key in order:
        if key not in envelope:
            continue
        value = envelope[key]
        if isinstance(value, list) and not value:
            continue
        if isinstance(value, dict) and key == "personal_context":
            if not value.get("uses_personal_dna") and len(value) <= 1:
                continue
            key = "active_genome_index_context"
            value = {
                **{k: v for k, v in value.items() if k != "uses_personal_dna"},
                "used": bool(value.get("uses_personal_dna")),
            }
        if isinstance(value, dict) and key == "negative_inference":
            value = {k: v for k, v in value.items() if k != "reason"}
            if not value.get("requires"):
                value.pop("requires", None)
            if not value.get("satisfied"):
                value.pop("satisfied", None)
        if isinstance(value, dict) and key in {"coverage", "observations", "query_scope"}:
            value = _compact_generic_value({k: v for k, v in value.items() if v not in (None, "", [], {})})
            if not value:
                continue
        if isinstance(value, list) and key == "notes":
            value = [_compact_scalar_value(item) for item in value if item]
            if not value:
                continue
        ordered[key] = value
    return ordered


def _compact_risk_source_plan(source_plan: JsonObject) -> JsonObject:
    compact = _select(source_plan, ("status", "investigation_type", "safe_external_targets", "write_back_rule"))
    compact["sources"] = [
        _select(source, ("source_id", "title", "query_mode", "best_for", "official_url"))
        for source in source_plan.get("source_order") or []
        if isinstance(source, dict)
    ]
    compact["review_steps"] = source_plan.get("review_steps") or []
    return compact


def _compact_review_target_summary(summary: object) -> JsonObject:
    if not isinstance(summary, dict):
        return {}
    compact = _select(
        summary,
        (
            "candidate_count",
            "ranked_candidate_count",
            "top_observed_support_level",
            "answerability_counts",
        ),
    )
    if "top_observed_candidate" in summary:
        compact["top_observed_review_target"] = summary["top_observed_candidate"]
    return compact


def _compact_evidence_view(evidence: JsonObject) -> JsonObject:
    compact = _select(evidence, ("agent_decision_required", "top_observed_candidate", "coverage", "warnings"))
    compact["rankings"] = [
        _select(
            candidate,
            (
                "candidate_id",
                "candidate_type",
                "rank",
                "score",
                "evidence_support_level",
                "answerability",
                "best_evidence_lane",
                "supporting_evidence",
                "counter_evidence",
            ),
        )
        for candidate in evidence.get("rankings") or []
        if isinstance(candidate, dict)
    ]
    return _compact_generic_value(compact)


def _compact_active_risk_evidence(active_evidence: JsonObject) -> JsonObject:
    compact = _select(
        active_evidence,
        ("status", "selection", "summary", "result_state"),
    )
    compact["candidate_summaries"] = [
        _select(candidate, ("candidate_id", "variant", "genes", "conditions", "evidence_groups", "target_match_status"))
        for candidate in active_evidence.get("candidate_summaries") or []
        if isinstance(candidate, dict)
    ]
    compact["candidate_review_groups"] = _compact_candidate_review_groups(active_evidence.get("candidate_review_groups"))
    return compact


_PGX_MATRIX_ROW_FIELDS = (
    "row_id",
    "row_type",
    "drug",
    "gene",
    "rsid",
    "variant_or_haplotype",
    "diplotype",
    "phenotype",
    "activity_score",
    "recommendation_text",
    "evidence_classes",
    "source_evidence_ids",
    "sample_evidence_ids",
    "stored_research_evidence_ids",
    "user_supplied_evidence_ids",
    "source_counts",
    "sample_relevance",
    "gene_determination",
    "readiness",
)


def _compact_pgx_matrix(value: object) -> JsonObject | None:
    if not isinstance(value, dict):
        return None
    rows = [row for row in value.get("rows") or [] if isinstance(row, dict)]
    return _drop_none(
        {
            "policy_id": value.get("policy_id"),
            "row_count": value.get("row_count"),
            # The rows carry their own ids; the trace states how the rows divide.
            "traceability": _select(
                value.get("traceability") if isinstance(value.get("traceability"), dict) else {},
                ("row_type_counts", "sample_relevance_state_counts"),
            ),
            # What a personal reading of any row still requires; the review sets it
            # once for all rows.
            "clinical_boundary": next((row["clinical_boundary"] for row in rows if row.get("clinical_boundary")), None),
            "rows": [_stated_fields(_select(row, _PGX_MATRIX_ROW_FIELDS)) for row in rows],
        }
    )


def _stated_fields(row: JsonObject) -> JsonObject:
    """The row's fields that state something: unset fields, empty lists and zero counts are left out."""

    stated: JsonObject = {}
    for key, value in row.items():
        if isinstance(value, dict):
            value = {
                name: item
                for name, item in value.items()
                if isinstance(item, bool) or item not in (None, [], 0)
            }
        if value not in (None, [], {}):
            stated[key] = value
    return stated


def _compact_candidate_review_groups(value: object) -> JsonObject | None:
    if not isinstance(value, dict):
        return None
    return _drop_none(
        {
            "policy_id": value.get("policy_id"),
            "group_count": value.get("group_count"),
            "group_counts_by_type": value.get("group_counts_by_type"),
            "groups": [
                _select(
                    group,
                    (
                        "group_id",
                        "group_type",
                        "gene",
                        "condition",
                        "candidate_ids",
                        "clinical_significance_counts",
                        "review_status_counts",
                        "evidence_groups",
                        "zygosity_counts",
                        "match_basis_counts",
                        "population_flags",
                        "interpretation_gates",
                        "target_match_status",
                    ),
                )
                for group in value.get("groups") or []
                if isinstance(group, dict)
            ],
        }
    )


def _compact_public_evidence(public_evidence: JsonObject) -> JsonObject:
    source_availability = public_evidence.get("source_availability")
    compact = _select(
        public_evidence,
        (
            "source_evidence_count",
            "live_public_evidence_count",
            "stored_source_evidence_count",
        ),
    )
    if isinstance(source_availability, dict):
        compact["source_availability"] = _select(
            source_availability,
            (
                "status",
                "live_public_evidence_count",
                "stored_source_evidence_count",
                "unavailable_source_count",
                "warning_source_count",
                "stored_research_status",
            ),
        )
        compact["sources"] = [
            _select(item, ("source_id", "status", "availability", "evidence_count", "warning_count"))
            for item in source_availability.get("sources") or []
        ]
    for key in ("clinpgx", "pgxdb", "fda_pgx"):
        value = public_evidence.get(key)
        if isinstance(value, dict):
            compact[key] = _compact_source_result(value)
    return compact


def _compact_source_result(value: JsonObject) -> JsonObject:
    compact = _select(value, ("status", "summary", "warnings", "clinical_verification"))
    for key in ("guideline_annotations", "clinical_annotations", "label_annotations", "pgx_records", "rows"):
        records = value.get(key)
        if isinstance(records, list):
            compact[key] = [_truncate_record(item) for item in records]
    return compact


def _compact_sample_evidence(sample_evidence: JsonObject) -> JsonObject:
    compact = _select(
        sample_evidence,
        (
            "sample_context_requested",
            "rsid_targets",
            "lookup_count",
            "sample_match_count",
            "stored_sample_evidence_count",
            "known_sample_pgx_evidence_count",
            "user_provided_sample_evidence_count",
            "pharmcat_sample_pgx_matrix_evidence_count",
            "total_sample_evidence_count",
            "technical_support_count",
            "sequencing_sample_match_count",
            "active_genome_index_context_available",
            "star_gene_targets",
            "star_allele_call_count",
            "star_marker_match_count",
        ),
    )
    compact["variant_matches"] = _variant_match_summaries(sample_evidence.get("variant_lookups") or [])
    compact["star_allele_calls"] = _star_call_summaries(sample_evidence.get("star_allele_calls") or [])
    determination = _compact_pharmacogene_determination(sample_evidence.get("pharmacogene_determination"))
    if determination:
        compact["pharmacogene_determination"] = determination
    known_sample_evidence = sample_evidence.get("known_sample_pgx_evidence") or []
    if known_sample_evidence:
        compact["known_sample_pgx_evidence"] = [_truncate_record(item) for item in known_sample_evidence]
    return compact


def _compact_pharmacogene_determination(value: object) -> JsonObject | None:
    """Keep what the hard pharmacogenes were and were not determined from.

    The states, the markers that were read, the allele classes this data type
    cannot carry, and the source each proxy tag rests on all stay: a host
    agent reading the review has to be able to say which of them applies.
    """

    if not isinstance(value, dict) or not value.get("record_count"):
        return None
    compact = _select(
        value,
        (
            "policy_id",
            "sample_context_requested",
            "record_count",
            "determination_state_counts",
            "coverage_state_counts",
            "undetermined_genes",
            "proxy_tag_alleles",
            "not_determined_hla_alleles",
            "required_evidence",
        ),
    )
    compact["records"] = [
        _stated_fields(
            {
                **_select(
                    record,
                    (
                        "gene",
                        "hla_allele",
                        "determination_class",
                        "determination_state",
                        "coverage_state",
                        "active_genome_index_data_types",
                        "diplotype_assignment_rule",
                        "marker_scope",
                        "no_proxy_tag_reason",
                        "proxy_tag_boundary",
                        "observation",
                        "population_validity",
                        "specialized_call",
                        "confirmation_required",
                        "required_evidence",
                        "next_operations",
                    ),
                ),
                "marker_observations": [
                    _select(
                        marker,
                        (
                            "rsid",
                            "observation_state",
                            "observed_alleles",
                            "variant_allele_count",
                            "star_alleles_with_variant_allele",
                        ),
                    )
                    for marker in record.get("marker_observations") or []
                    if isinstance(marker, dict)
                ],
                "not_determinable_allele_classes": [
                    _select(item, ("allele_class", "examples", "source_statement", "requires"))
                    for item in record.get("not_determinable_allele_classes") or []
                    if isinstance(item, dict)
                ],
                "proxy_tag": _select(
                    record.get("proxy_tag") if isinstance(record.get("proxy_tag"), dict) else {},
                    (
                        "rsid",
                        "reference_allele",
                        "variant_allele",
                        "validated_reference_populations",
                        "evaluated_cohorts",
                        "reported_performance",
                        "stated_limits",
                    ),
                ),
                "sources": [
                    _select(source, ("title", "identifier", "url"))
                    for source in record.get("sources") or []
                    if isinstance(source, dict)
                ],
            }
        )
        for record in value.get("records") or []
        if isinstance(record, dict)
    ]
    return compact


def _compact_answer_support(answer_support: JsonObject) -> JsonObject:
    compact = _select(
        answer_support,
        (
            "status",
            "public_signal_count",
            "sample_signal_count",
            "technical_sample_support",
            "clinical_boundary",
        ),
    )
    compact["matched_variant_associations"] = [
        _truncate_record(item)
        for item in answer_support.get("matched_variant_associations") or []
    ]
    compact["star_diplotype_summaries"] = [
        _truncate_record(item)
        for item in answer_support.get("star_diplotype_summaries") or []
    ]
    # Each source recommendation is a matrix row and a source record; it is not
    # stated a third time here.
    return compact


def _variant_match_summaries(lookups: list[object]) -> list[JsonObject]:
    matches = []
    for lookup in lookups:
        if not isinstance(lookup, dict):
            continue
        for match in lookup.get("sample_context", {}).get("matches") or []:
            matches.append(
                _select(
                    match,
                    (
                        "target",
                        "rsid",
                        "chrom",
                        "pos",
                        "ref",
                        "alt",
                        "genotype",
                        "depth",
                        "genotype_quality",
                        "filter",
                        "agi_source_format",
                        "agi_source_kind",
                        "selection",
                    ),
                )
            )
    return matches


def _star_call_summaries(calls: list[object]) -> list[JsonObject]:
    summaries = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        summary = _select(
            call,
            (
                "status",
                "gene",
                "genome_build",
                "definition_set",
                "definition_scope",
                "called_star_alleles",
                "diplotype",
                "warnings",
            ),
        )
        marker_calls = []
        for marker in call.get("marker_calls") or []:
            marker_calls.append(
                _select(
                    marker,
                    (
                        "star_allele",
                        "rsid",
                        "effect_allele",
                        "reference_allele",
                        "function",
                        "evidence_status",
                        "effect_allele_count",
                        "sample_calls",
                    ),
                )
            )
        summary["marker_calls"] = marker_calls
        summaries.append(summary)
    return summaries


def _leading_phase_call(key: object, value: object) -> bool:
    # VCF 4.5 permits a leading "/" in GT. Scope this exception to exact
    # genotype fields and their complete grammar, never arbitrary text.
    if not isinstance(value, str) or not value.startswith("/"):
        return False
    if key in ("GT", "genotype"):
        return bool(re.fullmatch(r"/(?:[0-9]{1,10}|[.])(?:[/|](?:[0-9]{1,10}|[.]))*", value))
    if key == "observed_genotype":
        return bool(re.fullmatch(r"/[ACGTN*-]+(?:[/|][ACGTN*-]+)*", value))
    return False


def _compact_generic_value(value: object, *, depth: int = 0) -> object:
    # A record's nested objects are part of the record and are delivered with it,
    # however deep the operation placed them.
    if isinstance(value, dict):
        compact: JsonObject = {}
        for key, item in value.items():
            if _leading_phase_call(key, item):
                compact[str(key)] = item
                continue
            if _omit_key(str(key)) or _is_local_path_value(item):
                continue
            compact[str(key)] = _compact_generic_value(item, depth=depth + 1)
        return compact
    if isinstance(value, list):
        # A result's own record lists are bounded by the operation (its `limit`
        # and source), so they are delivered whole; detail lists nested inside a
        # record are capped.
        if depth <= _RECORD_LIST_DEPTH:
            kept = value
        elif all(not isinstance(item, (dict, list)) for item in value):
            kept = value[:MAX_SCALAR_LIST_ITEMS]
        else:
            kept = value[:MAX_LIST_ITEMS]
        if all(_is_shallow_scalar_dict(item) for item in value):
            compacted = [_compact_shallow_scalar_dict(item) for item in kept]
        else:
            compacted = [_compact_generic_value(item, depth=depth + 1) for item in kept]
        if len(value) > len(kept):
            compacted.append({"omitted_count": len(value) - len(kept)})
        return compacted
    return _compact_scalar_value(value)


def _compact_scalar_value(value: object) -> object:
    if isinstance(value, str):
        if _looks_like_local_path(value):
            return "[omitted_local_path]"
        redacted = _redact_embedded_local_paths(value)
        if redacted != value:
            return redacted
    return value


def _is_shallow_scalar_dict(value: object) -> bool:
    return isinstance(value, dict) and all(not isinstance(item, (dict, list)) for item in value.values())


def _compact_shallow_scalar_dict(value: object) -> JsonObject:
    if not isinstance(value, dict):
        return {}
    compact: JsonObject = {}
    for key, item in value.items():
        if _leading_phase_call(key, item):
            compact[str(key)] = item
        elif not _omit_key(str(key)) and not _is_local_path_value(item):
            compact[str(key)] = _compact_scalar_value(item)
    return compact


def _compact_active_index(value: object) -> JsonObject | None:
    if not isinstance(value, dict):
        return None
    compact = _select(
        value,
        (
            "agi_id",
            "agi_snapshot_id",
            "sample_slug",
            "status",
            "agi_source_format",
            "agi_source_kind",
            "storage_mode",
            "agi_parent_snapshot_id",
            "agi_origin_snapshot_id",
            "agi_source_provider",
            "genome_build",
            "digitized",
            "availability",
            "active_genome_index_readiness",
            "intake_source",
        ),
    )
    if "active_genome_index_readiness" in compact:
        compact["active_genome_index_readiness"] = _compact_generic_value(compact["active_genome_index_readiness"])
    return compact


def _truncate_record(value: object) -> object:
    if not isinstance(value, dict):
        return value
    return _compact_generic_value(value, depth=1)


def _select(value: object, keys: tuple[str, ...]) -> JsonObject:
    if not isinstance(value, dict):
        return {}
    return {key: value[key] for key in keys if key in value}


def _omit_key(key: str) -> bool:
    lowered = key.lower()
    if lowered == "schema":
        return True
    if lowered in {"raw", "raw_json", "raw_calls", "external_calls", "record_research_payloads"}:
        return True
    if lowered in {
        "outputs",
        "project_dir",
        "work_dir",
        "evidence_dir",
        "reference_dir",
        "context_file",
        "registry_file",
        "shared_evidence_db",
        "workspace",
    }:
        return True
    return bool(
        lowered.endswith("_path")
        or lowered.endswith("_dir")
        or lowered.endswith("_file")
        or lowered.endswith("_db")
        or lowered.endswith("_gtf")
        or lowered.endswith("_bed")
        or lowered in {"output", "path", "db", "manifest_path"}
    )


def _is_local_path_value(value: object) -> bool:
    """A field that holds nothing but a local path says nothing to the host and is left out."""

    return isinstance(value, str) and _looks_like_local_path(value)


def _looks_like_local_path(value: str) -> bool:
    stripped = value.strip()
    return stripped.startswith(("/", "~/", "$GENOMI_HOME/"))


def _redact_embedded_local_paths(value: str) -> str:
    # Keep the surrounding structured error useful while removing host-local
    # path details from message/note strings.
    return _EMBEDDED_LOCAL_PATH_RE.sub(r"\g<prefix>[omitted_local_path]", value)


def _drop_none(value: JsonObject) -> JsonObject:
    return {key: item for key, item in value.items() if item is not None}
