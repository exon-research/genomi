from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import (
    ActiveGenomeIndexIncomplete as _ActiveGenomeIndexIncomplete,
)
from ...active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeedsReparse as _ActiveGenomeIndexNeedsReparse,
)
from ...active_genome_index.active_genome_index import (
    ActiveGenomeIndexSchemaTooNew as _ActiveGenomeIndexSchemaTooNew,
)
from ...active_genome_index.revisions import ActiveGenomeIndexArtifactIntegrityError
from ...capabilities.research import intent_research
from ...lab.agent_artifacts import brief_submission_input_schema
from ...lab.investigation_rounds import specialist_report_submission_input_schema
from ...lab.research_artifact_contract import (
    esm_substitution_analysis_input_schema,
    proto_blinded_design_input_schema,
    research_artifact_submission_input_schema,
    sequence_substitution_verification_input_schema,
)
from ...runtime import skill_assets
from .catalog_meta import (
    BASE_CAPABILITIES_IN_DEFAULT_TOOLS_LIST,
    CAPABILITY_METADATA,
    CAPABILITY_ORDER,
    EVIDENCE_PRODUCING_OPERATIONS,
    NAMESPACE_ORDER,
    TOOL_CATALOG_OPERATIONS,
    _operation_namespace,
)
from .coerce import _int, _list_str, _str, _with_defaults_applied
from .errors import JsonObject, OperationError
from .execution import (
    OperationExecutionContext,
    OperationExecutionContextError,
    activate_execution_context,
    reset_execution_context,
)
from .model import Operation, _operation_capability
from .handlers_agi_lifecycle import (
    _genomi_approve_agi_access,
    _genomi_assign_user_genome,
    _genomi_clear_default_user,
    _genomi_clear_selection,
    _genomi_describe_context,
    _genomi_list_agis,
    _genomi_remove_agi,
    _genomi_rename_user,
    _genomi_revoke_agi_access,
    _genomi_select_user,
    _genomi_set_default_user,
)
from .handlers_admin import (
    _genomi_install,
    _genomi_invoke,
    _genomi_parse_source,
    _genomi_search_indexes,
    _genomi_set_response_profile,
    _resources_libraries,
    _resources_list,
    _runtime_check_background_job,
)
from .handlers_genomilab import (
    _genomilab_check_request,
    _genomilab_create_investigation,
    _genomilab_execute_request,
    _genomilab_form_specialist_board,
    _genomilab_inspect_investigation,
    _genomilab_list_research_artifacts,
    _genomilab_list_research_tools,
    _genomilab_open_workspace,
    _genomilab_prepare_authorization,
    _genomilab_record_patient_observations,
    _genomilab_record_specialist_report,
    _genomilab_report_specialist_progress,
    _genomilab_revoke_context,
    _genomilab_submit_brief,
    _genomilab_submit_plan,
    _genomilab_submit_research_artifact,
    _genomilab_verify_sequence_substitution,
    _genomilab_run_esm_substitution_analysis,
    _genomilab_run_proto_blinded_experiment_design,
)
from .handlers_evidence_updates import (
    _evidence_updates_compare_finding_snapshot,
    _evidence_updates_record_finding_snapshot,
)
from .handlers_health_markers import (
    _health_markers_relate_measurements,
    _health_markers_scan_markers,
    _health_markers_list_domains,
)
from .handlers_rare_variants import (
    _rare_variants_list_secondary_findings_genes,
    _rare_variants_screen_secondary_findings,
    _rare_variants_triage_candidates,
)
from .handlers_ancestry_prs import (
    _ancestry_build_source_context,
    _ancestry_check_sample_overlap,
    _ancestry_estimate_population_context,
    _ancestry_list_reference_panels,
    _ancestry_project_pca,
    _nutrigenomics_build_source_context,
    _nutrigenomics_list_domains,
    _nutrigenomics_retrieve_domain_markers,
    _nutrigenomics_retrieve_variant_records,
    _prs_build_source_context,
    _prs_calculate_score,
    _prs_check_score_overlap,
    _prs_fetch_score_metadata,
    _prs_import_reference_genotypes,
    _prs_import_scoring_file,
    _prs_list_imported_scores,
    _prs_search_scores,
)
from .handlers_clinvar import _clinvar_match, _clinvar_scan
from .handlers_evidence_phenotype import (
    _cell_type_retrieve_canonical_markers,
    _disease_compare_phenotype_evidence,
    _disease_retrieve_clinical_drug_targets,
    _drug_compare_target_evidence,
    _evidence_gather_allele,
    _evidence_gather_gene,
    _evidence_packet,
    _evidence_query_research,
    _evidence_record_research,
    _evidence_search_research,
    _gene_retrieve_primary_disease_associations,
    _gwas_compare_trait_gene_evidence,
    _pathway_retrieve_member_genes,
    _phenotype_compare_gene_hpo_evidence,
    _phenotype_normalize,
    _population_fetch,
    _region_retrieve_feature_annotation,
    _risk_investigate,
    _trait_retrieve_gene_records,
)
from .handlers_pgx import (
    _clinpgx_lookup,
    _fda_pgx_lookup,
    _pgx_gene_requirements,
    _pgx_lookup,
    _pgx_medication_review,
    _pgx_outside_call_prepare,
    _pgx_outside_call_validate,
    _pgx_pharmcat,
    _pgx_pharmcat_import,
    _pgx_pharmcat_preflight,
    _pgx_pharmcat_status,
)
from .handlers_screen_journal import (
    _decode_build_dashboard_evidence,
    _decode_render_dashboard,
    _journal_append_entry,
    _journal_export_memory_artifact,
    _journal_search_entries,
    _journal_summarize_notebook,
    _screen_answer_gene,
    _screen_import_table_evidence_records,
    _screen_query_geo,
    _screen_retrieve_experiment_records,
)
from .handlers_sequence import (
    _sequence_analyze,
    _sequence_check_primers,
    _sequence_find_orfs,
    _sequence_kozak_context,
    _sequence_match_reference_records,
    _sequence_restriction_sites,
    _sequence_translate,
)
from .handlers_vcf_variant import (
    _agi_callability,
    _agi_build_reference_pass,
    _agi_genotype_support,
    _agi_qc,
    _agi_summary,
    _variant_fetch_effect_predictions,
    _variant_fetch_rsid_coordinates,
    _variant_lookup,
)
from .handlers_variant_gene import _variant_find_gene_variants


_AGI_REFERENCE = "reference"
_AGI_VARIANT = "variant"


OPERATIONS: list[Operation] = [
    Operation('genomi.check_background_job', _runtime_check_background_job),
    Operation('genomi.install', _genomi_install),
    Operation('genomi.describe_context', _genomi_describe_context),
    Operation('genomi.invoke', _genomi_invoke),
    Operation('genomi.check_libraries', _resources_libraries),
    Operation('genomi.list_resources', _resources_list),
    Operation('genomi.search_indexes', _genomi_search_indexes),
    Operation('active_genome_index.approve_access', _genomi_approve_agi_access),
    Operation('active_genome_index.revoke_access', _genomi_revoke_agi_access),
    Operation('active_genome_index.list', _genomi_list_agis),
    Operation('active_genome_index.remove', _genomi_remove_agi),
    Operation('active_genome_index.select_user', _genomi_select_user),
    Operation('active_genome_index.rename_user', _genomi_rename_user),
    Operation('active_genome_index.assign_user_genome', _genomi_assign_user_genome),
    Operation('active_genome_index.set_default_user', _genomi_set_default_user),
    Operation('genomi.set_response_profile', _genomi_set_response_profile),
    Operation('active_genome_index.clear_default_user', _genomi_clear_default_user),
    Operation('active_genome_index.clear_selection', _genomi_clear_selection),
    Operation('genomi.parse_source', _genomi_parse_source),
    Operation('genomilab.open_workspace', _genomilab_open_workspace),
    Operation('genomilab.create_investigation', _genomilab_create_investigation),
    Operation('genomilab.inspect_investigation', _genomilab_inspect_investigation),
    Operation('genomilab.form_specialist_board', _genomilab_form_specialist_board),
    Operation('genomilab.report_specialist_progress', _genomilab_report_specialist_progress),
    Operation(
        'genomilab.record_specialist_report',
        _genomilab_record_specialist_report,
        input_schema=specialist_report_submission_input_schema(),
    ),
    Operation('genomilab.prepare_authorization', _genomilab_prepare_authorization),
    Operation('genomilab.record_patient_observations', _genomilab_record_patient_observations),
    Operation('genomilab.submit_plan', _genomilab_submit_plan),
    Operation('genomilab.execute_request', _genomilab_execute_request),
    Operation('genomilab.check_request', _genomilab_check_request),
    Operation(
        'genomilab.submit_brief',
        _genomilab_submit_brief,
        input_schema=brief_submission_input_schema(),
    ),
    Operation(
        'genomilab.submit_research_artifact',
        _genomilab_submit_research_artifact,
        input_schema=research_artifact_submission_input_schema(),
    ),
    Operation(
        'genomilab.verify_sequence_substitution',
        _genomilab_verify_sequence_substitution,
        input_schema=sequence_substitution_verification_input_schema(),
    ),
    Operation(
        'genomilab.run_esm_substitution_analysis',
        _genomilab_run_esm_substitution_analysis,
        input_schema=esm_substitution_analysis_input_schema(),
    ),
    Operation(
        'genomilab.run_proto_blinded_experiment_design',
        _genomilab_run_proto_blinded_experiment_design,
        input_schema=proto_blinded_design_input_schema(),
    ),
    Operation('genomilab.list_research_artifacts', _genomilab_list_research_artifacts),
    Operation('genomilab.list_research_tools', _genomilab_list_research_tools),
    Operation('genomilab.revoke_context', _genomilab_revoke_context),
    Operation('active_genome_index.build_reference_pass', _agi_build_reference_pass),
    Operation('active_genome_index.summarize', _agi_summary),
    Operation('active_genome_index.classify_callset_qc', _agi_qc, agi_need=_AGI_REFERENCE),
    Operation('active_genome_index.classify_genotype_support', _agi_genotype_support, agi_need=_AGI_REFERENCE),
    Operation('active_genome_index.classify_region_callability', _agi_callability, agi_need=_AGI_REFERENCE),
    Operation('variant.resolve', _variant_lookup),
    Operation('variant.fetch_rsid_coordinates', _variant_fetch_rsid_coordinates),
    Operation('variant.fetch_effect_predictions', _variant_fetch_effect_predictions),
    Operation('variant.find_gene_variants', _variant_find_gene_variants, agi_need=_AGI_VARIANT),
    Operation('clinvar.match_variants', _clinvar_match),
    Operation('clinvar.scan_candidates', _clinvar_scan),
    Operation('ancestry.list_reference_panels', _ancestry_list_reference_panels),
    Operation('ancestry.check_sample_overlap', _ancestry_check_sample_overlap, agi_need=_AGI_REFERENCE),
    Operation('ancestry.project_pca', _ancestry_project_pca, agi_need=_AGI_REFERENCE),
    Operation('ancestry.estimate_population_context', _ancestry_estimate_population_context, agi_need=_AGI_REFERENCE),
    Operation('ancestry.build_source_context', _ancestry_build_source_context),
    Operation('prs.search_scores', _prs_search_scores),
    Operation('prs.fetch_score_metadata', _prs_fetch_score_metadata),
    Operation('prs.import_scoring_file', _prs_import_scoring_file),
    Operation('prs.import_reference_genotypes', _prs_import_reference_genotypes),
    Operation('prs.list_imported_scores', _prs_list_imported_scores),
    Operation('prs.check_score_overlap', _prs_check_score_overlap, agi_need=_AGI_REFERENCE),
    Operation('prs.calculate_score', _prs_calculate_score, agi_need=_AGI_REFERENCE),
    Operation('prs.build_source_context', _prs_build_source_context),
    Operation('health_markers.list_domains', _health_markers_list_domains),
    Operation('health_markers.scan_markers', _health_markers_scan_markers, agi_need=_AGI_REFERENCE),
    Operation('evidence_updates.record_finding_snapshot', _evidence_updates_record_finding_snapshot, agi_need=_AGI_VARIANT),
    Operation('evidence_updates.compare_finding_snapshot', _evidence_updates_compare_finding_snapshot, agi_need=_AGI_VARIANT),
    Operation('health_markers.relate_measurements', _health_markers_relate_measurements, agi_need=_AGI_REFERENCE),
    Operation('rare_variants.triage_candidates', _rare_variants_triage_candidates),
    Operation('rare_variants.screen_secondary_findings', _rare_variants_screen_secondary_findings, agi_need=_AGI_REFERENCE),
    Operation('rare_variants.list_secondary_findings_genes', _rare_variants_list_secondary_findings_genes),
    Operation('nutrigenomics.list_domains', _nutrigenomics_list_domains),
    Operation('nutrigenomics.build_source_context', _nutrigenomics_build_source_context),
    Operation('nutrigenomics.retrieve_domain_markers', _nutrigenomics_retrieve_domain_markers),
    Operation('nutrigenomics.retrieve_variant_records', _nutrigenomics_retrieve_variant_records),
    Operation('gnomad.fetch_population_frequency', _population_fetch),
    Operation('research.list_sources', lambda p: intent_research.source_catalog(target_type=p.get("target_type"), source_id=p.get("source_id"))),
    Operation('research.build_target_packet', _evidence_packet),
    Operation('variant.gather_allele_context', _evidence_gather_allele),
    Operation('variant.gather_gene_context', _evidence_gather_gene),
    Operation('phenotype.plan_risk_investigation', _risk_investigate),
    Operation('phenotype.normalize_terms', _phenotype_normalize),
    Operation('pathway.retrieve_members', _pathway_retrieve_member_genes),
    Operation('cell_type.retrieve_markers', _cell_type_retrieve_canonical_markers),
    Operation('region.retrieve_features', _region_retrieve_feature_annotation),
    Operation('phenotype.retrieve_gene_disease_associations', _gene_retrieve_primary_disease_associations),
    Operation('phenotype.compare_disease_evidence', _disease_compare_phenotype_evidence),
    Operation('phenotype.compare_gene_hpo_evidence', _phenotype_compare_gene_hpo_evidence),
    Operation('phenotype.compare_drug_target_evidence', _drug_compare_target_evidence),
    Operation('phenotype.retrieve_disease_drug_targets', _disease_retrieve_clinical_drug_targets),
    Operation('phenotype.retrieve_trait_gene_records', _trait_retrieve_gene_records),
    Operation('sequence.analyze', _sequence_analyze),
    Operation('sequence.match_reference', _sequence_match_reference_records),
    Operation('sequence.translate', _sequence_translate),
    Operation('sequence.find_orfs', _sequence_find_orfs),
    Operation('sequence.find_restriction_sites', _sequence_restriction_sites),
    Operation('sequence.classify_kozak', _sequence_kozak_context),
    Operation('sequence.check_primers', _sequence_check_primers),
    Operation('research.record', _evidence_record_research),
    Operation('research.query', _evidence_query_research),
    Operation('research.search', _evidence_search_research),
    Operation('journal.append_entry', _journal_append_entry),
    Operation('journal.search_entries', _journal_search_entries),
    Operation('journal.summarize', _journal_summarize_notebook),
    Operation('journal.export_memory', _journal_export_memory_artifact),
    Operation('pharmacogenomics.describe_gene_requirements', _pgx_gene_requirements),
    Operation('pharmacogenomics.review_medication', _pgx_medication_review),
    Operation('pharmacogenomics.preflight_pharmcat', _pgx_pharmcat_preflight, agi_need=_AGI_REFERENCE),
    Operation('pharmacogenomics.validate_outside_call_tsv', _pgx_outside_call_validate),
    Operation('pharmacogenomics.import_pharmcat_artifacts', _pgx_pharmcat_import),
    Operation('pharmacogenomics.prepare_outside_call_tsv', _pgx_outside_call_prepare),
    Operation('pharmacogenomics.run_pharmcat', _pgx_pharmcat),
    Operation('pharmacogenomics.check_pharmcat', _pgx_pharmcat_status),
    Operation('pharmacogenomics.fetch_clinpgx', _clinpgx_lookup),
    Operation('pharmacogenomics.fetch_fda_labels', _fda_pgx_lookup),
    Operation('pharmacogenomics.fetch_pgxdb', _pgx_lookup),
    Operation('gwas.compare_variant_associations', lambda p: intent_research.compare_gwas_variant_context(
            _str(p, "phenotype"),
            _list_str(p, "variants"),
            association_limit=_int(p, "association_limit", 200),
            api_url=p.get("api_url"),
            semantic_context=p.get("semantic_context"),
        )),
    Operation('gwas.compare_gene_associations', _gwas_compare_trait_gene_evidence),
    Operation('functional_genomics.retrieve_perturbation_records', _screen_retrieve_experiment_records),
    Operation('functional_genomics.query_geo', _screen_query_geo),
    Operation('functional_genomics.import_perturbation_table', _screen_import_table_evidence_records),
    Operation('functional_genomics.compare_gene_perturbation', _screen_answer_gene),
    Operation('decode.build_dashboard_evidence', _decode_build_dashboard_evidence, agi_need=_AGI_REFERENCE),
    Operation('decode.render_dashboard', _decode_render_dashboard, agi_need=_AGI_REFERENCE),
]

_OPERATION_BY_NAME = {operation.name: operation for operation in OPERATIONS}


def list_operations(
    capability: str | None = None,
    namespace: str | None = None,
) -> list[JsonObject]:
    return [
        operation.tool_definition()
        for operation in _select_operations(capability=capability, namespace=namespace)
    ]


def all_operations() -> list[JsonObject]:
    """Return tool definitions for every registered operation, ignoring the
    base-set filter. Used by tests and audit/debug paths that need a
    full inventory regardless of the base-set filter.
    """

    return [operation.tool_definition() for operation in OPERATIONS]


def operation_discovery_payload(
    capability: str | None = None,
    namespace: str | None = None,
) -> JsonObject:
    selected_operations = _select_operations(capability=capability, namespace=namespace)
    tools = [operation.tool_definition() for operation in selected_operations]
    payload: JsonObject = {"tools": tools}
    if capability is not None or namespace is not None:
        payload["default_tools"] = [
            operation.tool_definition()
            for operation in _select_operations()
        ]
        payload["skill_context"] = _focused_skill_context(selected_operations)
    return payload


def _focused_skill_context(operations: list[Operation]) -> JsonObject:
    """Return focused guidance beside an explicitly expanded tool category."""

    capability_ids = sorted({_operation_capability(operation) for operation in operations})
    documents: list[JsonObject] = []
    seen_paths: set[str] = set()
    for capability_id in capability_ids:
        metadata = CAPABILITY_METADATA.get(capability_id) or {}
        for relative_path in metadata.get("skill_documents") or []:
            path = str(relative_path)
            if path in seen_paths:
                continue
            seen_paths.add(path)
            candidate = skill_assets.skill_document_path(path)
            document: JsonObject = {
                "capability": capability_id,
                "path": path,
                "status": "available" if candidate is not None else "unavailable",
            }
            if candidate is not None:
                document["content"] = candidate.read_text(encoding="utf-8")
            documents.append(document)
    return {
        "capabilities": capability_ids,
        "default_complete": all(
            bool((CAPABILITY_METADATA.get(capability_id) or {}).get("default_complete"))
            for capability_id in capability_ids
        ),
        "documents": documents,
    }


def _select_operations(
    capability: str | None = None,
    namespace: str | None = None,
) -> list[Operation]:
    capability_key = _optional_capability(capability)
    namespace_key = _optional_namespace(namespace)
    # No filter: return the base set (genomi + journal capabilities plus the
    # genomi.invoke dispatcher). Capability tools outside the base set are
    # reached via genomi.invoke after the agent reads the relevant skill
    # markdown.
    # Explicit capability/namespace filter: return every op in that scope,
    # used by `genomi tools --capability X` CLI debug and capability browsing.
    if capability_key is None and namespace_key is None:
        selected = [
            operation for operation in OPERATIONS
            if _operation_capability(operation) in BASE_CAPABILITIES_IN_DEFAULT_TOOLS_LIST
        ]
    else:
        selected = list(OPERATIONS)
    if capability_key is not None:
        selected = [operation for operation in selected if _operation_capability(operation) == capability_key]
    if namespace_key is not None:
        selected = [operation for operation in selected if _operation_namespace(operation.name) == namespace_key]
    return selected


def _optional_capability(capability: Any) -> str | None:
    if capability in (None, ""):
        return None
    capability_key = str(capability)
    if capability_key not in CAPABILITY_METADATA:
        raise OperationError("invalid_params", f"capability must be one of: {', '.join(CAPABILITY_ORDER)}")
    return capability_key


def _optional_namespace(namespace: Any) -> str | None:
    if namespace in (None, ""):
        return None
    namespace_key = str(namespace)
    if namespace_key not in NAMESPACE_ORDER:
        raise OperationError("invalid_params", f"namespace must be one of: {', '.join(NAMESPACE_ORDER)}")
    return namespace_key


def get_operation(name: str) -> Operation:
    try:
        return _OPERATION_BY_NAME[name]
    except KeyError as exc:
        raise _unknown_operation_error(name) from exc


def require_params_in_input_schema(name: str, params: JsonObject, *, details: JsonObject | None = None) -> None:
    """Refuse a host call whose parameter names do not fit the tool's input schema.

    Every problem is reported at once with the accepted parameters, so one
    failed call is enough for the host to correct the shape.
    """

    input_schema = get_operation(name).tool_definition()["inputSchema"]
    properties: JsonObject = input_schema.get("properties") or {}
    unknown_params = sorted(set(params) - set(properties))
    missing_required_params = [
        required for required in input_schema.get("required") or [] if params.get(required) in (None, "", [])
    ]
    if not unknown_params and not missing_required_params:
        return
    raise OperationError(
        "invalid_params",
        f"{name} params do not fit its input schema.",
        details={
            **(details or {}),
            "unknown_params": unknown_params,
            "missing_required_params": missing_required_params,
            "accepted_params": {
                accepted: {key: prop[key] for key in ("type", "enum", "items", "default") if key in prop}
                for accepted, prop in properties.items()
            },
        },
    )


def _unknown_operation_error(name: str) -> OperationError:
    """Name the registered operations the host can choose from instead."""

    namespace = name.split(".", 1)[0]
    details: JsonObject = {"requested_operation": name}
    in_namespace = sorted(
        operation for operation in _OPERATION_BY_NAME if operation.split(".", 1)[0] == namespace
    )
    if in_namespace:
        details["available_operations"] = in_namespace
        skill_documents = sorted(
            {
                str(skill_assets.skill_document_path(skill) or skill)
                for operation in in_namespace
                if (skill := str(TOOL_CATALOG_OPERATIONS.get(operation, {}).get("skill") or ""))
            }
        )
        if skill_documents:
            details["skill_documents"] = skill_documents
    else:
        details["closest_operations"] = difflib.get_close_matches(
            name, list(_OPERATION_BY_NAME), n=5, cutoff=0.5
        )
        details["operation_namespaces"] = list(NAMESPACE_ORDER)
    return OperationError("unknown_operation", f"Unknown operation: {name}", details=details)


def _stamp_reference_pending_if_due(name: str, params: JsonObject, result: object) -> object:
    operation = _OPERATION_BY_NAME.get(name)
    if (
        operation is None
        or operation.agi_need != _AGI_REFERENCE
        or not isinstance(result, dict)
        or "reference_pending" in result
    ):
        return result
    from . import agi_access

    state = agi_access.reference_state_for_call(params, agi_id=params.get("agi_id"))
    if state is None:
        return result
    # Relay the reconciled state from the readiness layer at the exact read that
    # needs the reference surface, so the host learns the tail's state without
    # guessing when to poll. The wording and the failed/running decision are made
    # once, in active_genome_index_readiness; the chokepoint composes nothing of
    # its own — if Phase B died, `failed` and the re-run note already say so.
    result["reference_pending"] = True
    if state.get("note"):
        result["reference_pending_note"] = state["note"]
    if state.get("failed"):
        result["reference_pending_failed"] = True
        if state.get("retry_operation"):
            result["retry_operation"] = state["retry_operation"]
    if state.get("reference_pass"):
        result["reference_pass"] = state["reference_pass"]
    return result


def call_operation(
    name: str,
    params: JsonObject | None = None,
    *,
    execution_context: OperationExecutionContext | None = None,
) -> JsonObject:
    """Dispatch one operation with an optional explicit host context.

    ``execution_context`` is intentionally absent from every tool schema and
    keyword-only. Clearing/restoring it on every call prevents an embedded
    host from accidentally lending its process-local resources to an
    unannotated nested operation.
    """

    safe_params = params or {}
    if not isinstance(safe_params, dict):
        raise OperationError("invalid_params", "operation params must be an object")
    if execution_context is not None and not isinstance(
        execution_context, OperationExecutionContext
    ):
        raise OperationError(
            "invalid_operation_execution_context",
            "execution_context must be an OperationExecutionContext issued by an embedded host.",
        )
    try:
        if execution_context is not None:
            execution_context.validate_call(name, safe_params)
        execution_token = activate_execution_context(execution_context)
    except OperationExecutionContextError as exc:
        raise OperationError(exc.code, str(exc)) from exc

    try:
        result = _call_operation_bound(name, safe_params)
        if execution_context is not None and isinstance(result, dict):
            try:
                annotations = execution_context.validate_call(name, safe_params)
            except OperationExecutionContextError as exc:
                raise OperationError(exc.code, str(exc)) from exc
            for key, value in annotations.items():
                if key in result:
                    raise OperationError(
                        "operation_execution_context_annotation_conflict",
                        f"The execution context cannot overwrite result field {key!r}.",
                    )
                result[key] = value
        return result
    finally:
        reset_execution_context(execution_token)


def _call_operation_bound(name: str, params: JsonObject) -> JsonObject:
    operation = get_operation(name)
    safe_params = params
    try:
        result = operation.handler(safe_params)
    except OperationError:
        # Already structured — pass through so MCP/job_worker emits a clean
        # error envelope instead of background_job_exception.
        raise
    except FileNotFoundError as exc:
        # A required path artifact is missing. Most often this is the
        # Active Genome Index ClinVar match file or an evidence db that hasn't been
        # materialized yet. Surface it as a structured error so agents know
        # which file to produce.
        raise OperationError("needs_file", f"required file not found: {exc}") from exc
    except ActiveGenomeIndexArtifactIntegrityError as exc:
        raise OperationError(
            "active_genome_index_artifact_integrity_failed",
            str(exc),
        ) from exc
    except ValueError as exc:
        # Library functions raise ValueError for missing/invalid required
        # inputs (e.g. "<op> requires gene or condition"). Convert to a
        # structured error so the agent gets an actionable message instead
        # of a background_job_exception.
        raise OperationError("needs_input", str(exc)) from exc
    except _ActiveGenomeIndexNeedsReparse as exc:
        # An on-disk Active Genome Index predates the current schema; the
        # capability tool can't safely read it. Surface a structured code so
        # the agent knows to call genomi.parse_source first.
        raise OperationError("active_genome_index_needs_reparse", str(exc)) from exc
    except _ActiveGenomeIndexSchemaTooNew as exc:
        # The on-disk Active Genome Index was built by a newer Genomi runtime than this
        # one. The agent must upgrade Genomi before reading.
        raise OperationError("active_genome_index_schema_too_new", str(exc)) from exc
    except _ActiveGenomeIndexIncomplete as exc:
        # The Active Genome Index is missing or still building. Surface a
        # structured code so the agent knows to run/await genomi.parse_source —
        # one central message instead of each capability hand-rolling its own
        # incomplete-index status.
        raise OperationError("active_genome_index_incomplete", str(exc)) from exc
    result = _with_defaults_applied(name, safe_params, result)
    result = _stamp_reference_pending_if_due(name, safe_params, result)
    return _ensure_envelope(name, result)


def _ensure_envelope(name: str, result: object) -> object:
    if not isinstance(result, dict):
        return result
    if isinstance(result.get("evidence_envelope"), dict):
        return result
    if name not in EVIDENCE_PRODUCING_OPERATIONS and not _result_needs_guidance(result):
        return result
    try:
        from ...evidence import envelope as _env

        result["evidence_envelope"] = _env.derive_default_envelope(name, result)
    except Exception:
        # Never let envelope derivation break the underlying operation result.
        pass
    return result


def _result_needs_guidance(result: dict[str, object]) -> bool:
    status = str(result.get("status") or "").lower()
    if status in {
        "in_progress",
        "requires_library_install",
        "needs_library_install",
        "source_unavailable",
        "source_unavailable_no_evidence",
        "error",
        "unavailable",
        "failed",
    }:
        return True
    return status.startswith(
        (
            "invalid",
            "missing",
            "wrong",
            "blocked",
            "needs",
            "requires",
            "not_",
            "no_",
        )
    ) or status.endswith("_failed")


def load_params(params_json: str | None, params_file: str | Path | None) -> JsonObject:
    if params_json and params_file:
        raise OperationError("invalid_params", "use --params or --params-file, not both")
    if params_file:
        with Path(params_file).open("r", encoding="utf-8") as handle:
            value = json.load(handle)
    elif params_json:
        value = json.loads(params_json)
    else:
        value = {}
    if not isinstance(value, dict):
        raise OperationError("invalid_params", "params must decode to a JSON object")
    return value
