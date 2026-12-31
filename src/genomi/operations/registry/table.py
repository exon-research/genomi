from __future__ import annotations

import json
from pathlib import Path

from ...active_genome_index.active_genome_index import (
    ActiveGenomeIndexIncomplete as _ActiveGenomeIndexIncomplete,
)
from ...active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeedsMigration as _ActiveGenomeIndexNeedsMigration,
    ActiveGenomeIndexNeedsReparse as _ActiveGenomeIndexNeedsReparse,
)
from ...active_genome_index.active_genome_index import (
    ActiveGenomeIndexSchemaTooNew as _ActiveGenomeIndexSchemaTooNew,
)
from ...active_genome_index.coordinate_build import AgiBuildMismatch
from ...active_genome_index.reader import CappedCallset, MultipleSamples
from ...active_genome_index.read_scope import SnapshotChanged, agi_read_scope, check_snapshot, single_snapshot_batch
from ...active_genome_index.revisions import ActiveGenomeIndexArtifactIntegrityError
from ...runtime.context.agi_access import AgiApprovalRequired
from ...runtime.context.session_calls import approved_call_scope, record_completed_call
from ...runtime.research_parameters import InvalidResearchParameter, research_parameters
from ...runtime.job_context import requires_single_snapshot
from .catalog_meta import EVIDENCE_PRODUCING_OPERATIONS, JOURNAL_LINKABLE_OPERATIONS
from .discovery import capability_index, focused_skill_context, select_operations, unknown_operation_error
from .coerce import _with_defaults_applied
from . import session_gates
from .errors import JsonObject, OperationError
from .model import Operation


_AGI_REFERENCE = "reference"
_AGI_VARIANT = "variant"


OPERATIONS: list[Operation] = [
    Operation('genomi.check_background_job', 'handlers_admin._runtime_check_background_job'),
    Operation('genomi.install', 'handlers_admin._genomi_install'),
    Operation('genomi.describe_context', 'handlers_agi_lifecycle._genomi_describe_context'),
    Operation('genomi.invoke', 'handlers_admin._genomi_invoke'),
    Operation('genomi.check_libraries', 'handlers_admin._resources_libraries'),
    Operation('genomi.list_resources', 'handlers_admin._resources_list'),
    Operation('genomi.search_indexes', 'handlers_search._genomi_search_indexes'),
    Operation('active_genome_index.approve_access', 'handlers_agi_lifecycle._genomi_approve_agi_access'),
    Operation('active_genome_index.revoke_access', 'handlers_agi_lifecycle._genomi_revoke_agi_access'),
    Operation('active_genome_index.list', 'handlers_agi_lifecycle._genomi_list_agis'),
    Operation('active_genome_index.list_privacy_activity', 'handlers_agi_lifecycle._genomi_list_privacy_activity'),
    Operation('active_genome_index.migrate', 'handlers_admin._agi_migrate'),
    Operation('active_genome_index.archive_originals', 'handlers_preservation._agi_archive_originals'),
    Operation('active_genome_index.extract_originals', 'handlers_preservation._agi_extract_originals'),
    Operation('active_genome_index.verify_integrity', 'handlers_preservation._agi_verify_integrity'),
    Operation('active_genome_index.collect_archive', 'handlers_preservation._agi_collect_archive'),
    Operation('active_genome_index.export_backup', 'handlers_portable._agi_export_backup'),
    Operation('active_genome_index.verify_backup', 'handlers_portable._agi_verify_backup'),
    Operation('active_genome_index.restore_backup', 'handlers_portable._agi_restore_backup'),
    Operation('active_genome_index.prepare_transfer', 'handlers_portable._agi_prepare_transfer'),
    Operation('active_genome_index.export_transfer', 'handlers_portable._agi_export_transfer'),
    Operation('active_genome_index.restore_transfer', 'handlers_portable._agi_restore_transfer'),
    Operation('active_genome_index.inspect_reads', 'handlers_preservation._agi_inspect_reads'),
    Operation('active_genome_index.reanalyze', 'handlers_preservation._agi_reanalyze'),
    Operation('active_genome_index.move_originals', 'handlers_agi_lifecycle._genomi_move_originals'),
    Operation('active_genome_index.remove', 'handlers_agi_lifecycle._genomi_remove_agi'),
    Operation('active_genome_index.select_user', 'handlers_agi_lifecycle._genomi_select_user'),
    Operation('active_genome_index.rename_user', 'handlers_agi_lifecycle._genomi_rename_user'),
    Operation('active_genome_index.assign_user_genome', 'handlers_agi_lifecycle._genomi_assign_user_genome'),
    Operation('active_genome_index.set_default_user', 'handlers_agi_lifecycle._genomi_set_default_user'),
    Operation('genomi.set_response_profile', 'handlers_admin._genomi_set_response_profile'),
    Operation('active_genome_index.clear_default_user', 'handlers_agi_lifecycle._genomi_clear_default_user'),
    Operation('active_genome_index.clear_selection', 'handlers_agi_lifecycle._genomi_clear_selection'),
    Operation('genomi.parse_source', 'handlers_intake._genomi_parse_source'),
    Operation('active_genome_index.build_reference_pass', 'handlers_vcf_variant._agi_build_reference_pass'),
    Operation('active_genome_index.summarize', 'handlers_vcf_variant._agi_summary'),
    Operation('active_genome_index.classify_callset_qc', 'handlers_vcf_variant._agi_qc', agi_need=_AGI_REFERENCE),
    Operation('active_genome_index.query_records', 'handlers_sample_records.query', agi_need=_AGI_REFERENCE),
    Operation('active_genome_index.join_sites', 'handlers_sample_records.join', agi_need=_AGI_REFERENCE),
    Operation('active_genome_index.classify_genotype_support', 'handlers_vcf_variant._agi_genotype_support', agi_need=_AGI_REFERENCE),
    Operation('active_genome_index.classify_region_callability', 'handlers_vcf_variant._agi_callability', agi_need=_AGI_REFERENCE),
    Operation('variant.resolve', 'handlers_vcf_variant._variant_lookup'),
    Operation('variant.fetch_rsid_coordinates', 'handlers_vcf_variant._variant_fetch_rsid_coordinates'),
    Operation('variant.fetch_effect_predictions', 'handlers_vcf_variant._variant_fetch_effect_predictions'),
    Operation('variant.match_effect_predictions', 'handlers_variant_predictions._variant_materialize_effect_predictions', agi_need=_AGI_VARIANT),
    Operation('variant.query_effect_predictions', 'handlers_variant_predictions._variant_query_effect_predictions', agi_need=_AGI_VARIANT),
    Operation('variant.find_gene_variants', 'handlers_variant_gene._variant_find_gene_variants', agi_need=_AGI_VARIANT),
    Operation('clinvar.match_variants', 'handlers_clinvar._clinvar_match', agi_need=_AGI_VARIANT),
    Operation('clinvar.query_matches', 'handlers_clinvar._clinvar_query_matches', agi_need=_AGI_VARIANT),
    Operation('clinvar.scan_candidates', 'handlers_clinvar._clinvar_scan', agi_need=_AGI_VARIANT),
    Operation('ancestry.list_reference_panels', 'handlers_ancestry_prs._ancestry_list_reference_panels'),
    Operation('ancestry.check_sample_overlap', 'handlers_ancestry_prs._ancestry_check_sample_overlap', agi_need=_AGI_REFERENCE),
    Operation('ancestry.project_pca', 'handlers_ancestry_prs._ancestry_project_pca', agi_need=_AGI_REFERENCE),
    Operation('ancestry.estimate_population_context', 'handlers_ancestry_prs._ancestry_estimate_population_context', agi_need=_AGI_REFERENCE),
    Operation('ancestry.build_source_context', 'handlers_ancestry_prs._ancestry_build_source_context'),
    Operation('prs.search_scores', 'handlers_ancestry_prs._prs_search_scores'),
    Operation('prs.fetch_score_metadata', 'handlers_ancestry_prs._prs_fetch_score_metadata'),
    Operation('prs.import_scoring_file', 'handlers_ancestry_prs._prs_import_scoring_file'),
    Operation('prs.import_reference_genotypes', 'handlers_ancestry_prs._prs_import_reference_genotypes'),
    Operation('prs.list_imported_scores', 'handlers_ancestry_prs._prs_list_imported_scores'),
    Operation('prs.check_score_overlap', 'handlers_ancestry_prs._prs_check_score_overlap', agi_need=_AGI_REFERENCE),
    Operation('prs.calculate_score', 'handlers_ancestry_prs._prs_calculate_score', agi_need=_AGI_REFERENCE),
    Operation('prs.build_source_context', 'handlers_ancestry_prs._prs_build_source_context'),
    Operation('health_markers.list_domains', 'handlers_health_markers._health_markers_list_domains'),
    Operation('health_markers.review_genome', 'handlers_health_markers._health_markers_review_genome', agi_need=_AGI_REFERENCE),
    Operation('health_markers.scan_markers', 'handlers_health_markers._health_markers_scan_markers', agi_need=_AGI_REFERENCE),
    Operation('evidence_updates.record_finding_snapshot', 'handlers_evidence_updates._evidence_updates_record_finding_snapshot', agi_need=_AGI_VARIANT),
    Operation('evidence_updates.compare_finding_snapshot', 'handlers_evidence_updates._evidence_updates_compare_finding_snapshot', agi_need=_AGI_VARIANT),
    Operation('health_markers.relate_measurements', 'handlers_health_markers._health_markers_relate_measurements', agi_need=_AGI_REFERENCE),
    Operation('rare_variants.triage_candidates', 'handlers_rare_variants._rare_variants_triage_candidates', agi_need=_AGI_VARIANT),
    Operation('rare_variants.screen_secondary_findings', 'handlers_rare_variants._rare_variants_screen_secondary_findings', agi_need=_AGI_REFERENCE),
    Operation('rare_variants.list_secondary_findings_genes', 'handlers_rare_variants._rare_variants_list_secondary_findings_genes'),
    Operation('nutrigenomics.list_domains', 'handlers_ancestry_prs._nutrigenomics_list_domains'),
    Operation('nutrigenomics.build_source_context', 'handlers_ancestry_prs._nutrigenomics_build_source_context'),
    Operation('nutrigenomics.retrieve_domain_markers', 'handlers_ancestry_prs._nutrigenomics_retrieve_domain_markers'),
    Operation('nutrigenomics.retrieve_variant_records', 'handlers_ancestry_prs._nutrigenomics_retrieve_variant_records'),
    Operation('gnomad.fetch_population_frequency', 'handlers_evidence_phenotype._population_fetch'),
    Operation('research.list_sources', 'handlers_research._research_list_sources'),
    Operation('research.build_target_packet', 'handlers_research._evidence_packet'),
    Operation('variant.gather_allele_context', 'handlers_evidence_phenotype._evidence_gather_allele', agi_need=_AGI_REFERENCE),
    Operation('variant.gather_gene_context', 'handlers_evidence_phenotype._evidence_gather_gene', agi_need=_AGI_VARIANT),
    Operation('phenotype.plan_risk_investigation', 'handlers_evidence_phenotype._risk_investigate'),
    Operation('phenotype.normalize_terms', 'handlers_evidence_phenotype._phenotype_normalize'),
    Operation('pathway.retrieve_members', 'handlers_evidence_phenotype._pathway_retrieve_member_genes'),
    Operation('cell_type.retrieve_markers', 'handlers_evidence_phenotype._cell_type_retrieve_canonical_markers'),
    Operation('region.retrieve_features', 'handlers_evidence_phenotype._region_retrieve_feature_annotation'),
    Operation('phenotype.retrieve_gene_disease_associations', 'handlers_evidence_phenotype._gene_retrieve_primary_disease_associations'),
    Operation('phenotype.compare_disease_evidence', 'handlers_evidence_phenotype._disease_compare_phenotype_evidence'),
    Operation('phenotype.compare_gene_hpo_evidence', 'handlers_evidence_phenotype._phenotype_compare_gene_hpo_evidence'),
    Operation('phenotype.compare_drug_target_evidence', 'handlers_evidence_phenotype._drug_compare_target_evidence'),
    Operation('phenotype.retrieve_disease_drug_targets', 'handlers_evidence_phenotype._disease_retrieve_clinical_drug_targets'),
    Operation('phenotype.retrieve_trait_gene_records', 'handlers_evidence_phenotype._trait_retrieve_gene_records'),
    Operation('sequence.analyze', 'handlers_sequence._sequence_analyze'),
    Operation('sequence.match_reference', 'handlers_sequence._sequence_match_reference_records'),
    Operation('sequence.translate', 'handlers_sequence._sequence_translate'),
    Operation('sequence.find_orfs', 'handlers_sequence._sequence_find_orfs'),
    Operation('sequence.find_restriction_sites', 'handlers_sequence._sequence_restriction_sites'),
    Operation('sequence.classify_kozak', 'handlers_sequence._sequence_kozak_context'),
    Operation('sequence.check_primers', 'handlers_sequence._sequence_check_primers'),
    Operation('sequence.verify_protein_substitution', 'handlers_sequence._sequence_verify_protein_substitution'),
    Operation('sequence.run_substitution_model', 'handlers_sequence._sequence_run_substitution_model'),
    Operation('sequence.run_experiment_design_model', 'handlers_sequence._sequence_run_experiment_design_model'),
    Operation('research.inspect_publications', 'handlers_research._inspect_publications'),
    Operation('research.fetch_source_records', 'handlers_research._fetch_source_records'),
    Operation('research.record', 'handlers_research._evidence_record_research'),
    Operation('research.query', 'handlers_research._evidence_query_research'),
    Operation('research.search', 'handlers_research._evidence_search_research'),
    Operation('journal.append_entry', 'handlers_screen_journal._journal_append_entry'),
    Operation('journal.search_entries', 'handlers_screen_journal._journal_search_entries'),
    Operation('journal.summarize', 'handlers_screen_journal._journal_summarize_notebook'),
    Operation('journal.export_memory', 'handlers_screen_journal._journal_export_memory_artifact'),
    Operation('pharmacogenomics.describe_gene_requirements', 'handlers_pgx._pgx_gene_requirements'),
    Operation('pharmacogenomics.review_medication', 'handlers_pgx._pgx_medication_review'),
    Operation('pharmacogenomics.preflight_pharmcat', 'handlers_pgx._pgx_pharmcat_preflight', agi_need=_AGI_REFERENCE),
    Operation('pharmacogenomics.validate_outside_call_tsv', 'handlers_pgx._pgx_outside_call_validate'),
    Operation('pharmacogenomics.import_pharmcat_artifacts', 'handlers_pgx._pgx_pharmcat_import'),
    Operation('pharmacogenomics.prepare_outside_call_tsv', 'handlers_pgx._pgx_outside_call_prepare'),
    Operation('pharmacogenomics.run_pharmcat', 'handlers_pgx._pgx_pharmcat'),
    Operation('pharmacogenomics.check_pharmcat', 'handlers_pgx._pgx_pharmcat_status'),
    Operation('pharmacogenomics.fetch_clinpgx', 'handlers_pgx._clinpgx_lookup'),
    Operation('pharmacogenomics.fetch_fda_labels', 'handlers_pgx._fda_pgx_lookup'),
    Operation('pharmacogenomics.fetch_pgxdb', 'handlers_pgx._pgx_lookup'),
    Operation('gwas.compare_variant_associations', 'handlers_evidence_phenotype._gwas_compare_variant_context'),
    Operation('gwas.compare_gene_associations', 'handlers_evidence_phenotype._gwas_compare_trait_gene_evidence'),
    Operation('functional_genomics.retrieve_perturbation_records', 'handlers_screen_journal._screen_retrieve_experiment_records'),
    Operation('functional_genomics.query_geo', 'handlers_screen_journal._screen_query_geo'),
    Operation('functional_genomics.import_perturbation_table', 'handlers_screen_journal._screen_import_table_evidence_records'),
    Operation('functional_genomics.compare_gene_perturbation', 'handlers_screen_journal._screen_answer_gene'),
]

_OPERATION_BY_NAME = {operation.name: operation for operation in OPERATIONS}


def list_operations(
    capability: str | None = None,
    namespace: str | None = None,
) -> list[JsonObject]:
    return [
        operation.tool_definition()
        for operation in select_operations(OPERATIONS, capability, namespace)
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
    *,
    operation: str | None = None,
    operations: list[str] | None = None,
) -> JsonObject:
    """Browse the directory, expand a category, or inspect exact contracts."""
    exact = operation is not None or operations is not None
    if operations is not None:
        from .validation import require_params_in_input_schema

        if operation is not None or capability is not None or namespace is not None:
            raise OperationError("invalid_params", "Supply operations as the only selector.")
        require_params_in_input_schema("genomi.list_resources", {"tools": {"operations": operations}})
        selected = [get_operation(name) for name in operations]
    elif operation is not None:
        if not isinstance(operation, str) or not operation.strip() or capability is not None or namespace is not None:
            raise OperationError("invalid_params", "Supply one qualified operation alone.")
        selected = [get_operation(operation)]
    else:
        selected = select_operations(OPERATIONS, capability, namespace)
    tools = [op.tool_definition() for op in selected]
    if not exact and not capability and not namespace:
        # Give streaming clients the selectors before the full direct contracts.
        return {"capability_index": capability_index(), "tools": tools}
    return {"tools": tools, "skill_context": focused_skill_context(selected, exact=exact)}


def get_operation(name: str) -> Operation:
    try:
        return _OPERATION_BY_NAME[name]
    except KeyError as exc:
        raise unknown_operation_error(name) from exc


def _stamp_reference_pending_if_due(name: str, params: JsonObject, result: object) -> object:
    operation = _OPERATION_BY_NAME.get(name)
    if (
        operation is None
        or operation.agi_need != _AGI_REFERENCE
        or not isinstance(result, dict)
        or (name == "variant.gather_allele_context" and not result.get("agi_snapshot_id"))
        or result.get("coverage_state") == "out_of_scope_for_input"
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


def _read_the_genome(operation: Operation, result: object) -> bool:
    """Whether a completed call read the person's genome: what its envelope says, else what the operation declares."""
    envelope = result.get("evidence_envelope") if isinstance(result, dict) else None
    personal = envelope.get("personal_context") if isinstance(envelope, dict) else None
    if isinstance(personal, dict) and "uses_personal_dna" in personal:
        return bool(personal["uses_personal_dna"])
    return any(access.startswith(("active_genome_index", "local_private")) for access in operation.data_access)


def _record_evidence(operation: Operation, params: JsonObject, result: object, *, withheld: bool) -> None:
    """A missing or changed private pin must never produce a public receipt."""
    try:
        agi = None
        if not withheld and _read_the_genome(operation, result):
            agi = approved_call_scope()
            if (agi is None or params.get("agi_id") not in (None, agi.agi_id)
                    or params.get("include_known_active_genome_indexes")):
                return
            check_snapshot(agi.agi_snapshot_id)
        clinvar_digest = None
        if operation.name == "variant.resolve" and agi:
            try:
                from ...capabilities.variant.variant_lookup.clinvar_revision import receipt_digest

                clinvar_digest = receipt_digest(params, result)
            except Exception:  # noqa: BLE001 - keep the ordinary receipt even if the reading cannot be identified
                pass
        record_completed_call(operation.name, params, result, agi=agi, clinvar_digest=clinvar_digest)
    except Exception:  # noqa: BLE001 - a receipt must not change the operation's outcome
        return


def call_operation(name: str, params: JsonObject | None = None) -> JsonObject:
    """Dispatch one operation."""

    safe_params = {} if params is None else params
    if not isinstance(safe_params, dict):
        raise OperationError("invalid_params", "operation params must be an object")
    with single_snapshot_batch() if requires_single_snapshot(name, safe_params) else agi_read_scope():
        return _call_operation_bound(name, safe_params)


def _call_operation_bound(name: str, params: JsonObject) -> JsonObject:
    operation = get_operation(name)
    safe_params = params
    try:
        with research_parameters(operation.input_schema.get('properties', {}), safe_params) as overrides, \
                session_gates.approved_reads(operation, safe_params) as withheld_for:
            if any(safe_params.get(key) for key in ("matches", "db", "shared_db")):
                from .agi_access import require_artifact_access

                require_artifact_access(safe_params)
            # The last gate: a request refused above was never the person's to approve or to see as sent.
            with session_gates.public_lookup(operation, safe_params):
                result = operation.handler(safe_params)
            if overrides and isinstance(result, dict):
                result = dict(result, research_parameters=overrides)
            if withheld_for and isinstance(result, dict):
                result = dict(result, genome_not_read={"reason": "outside_approved_read_targets", "read_targets": withheld_for})
            if name in JOURNAL_LINKABLE_OPERATIONS:
                _record_evidence(operation, safe_params, result, withheld=bool(withheld_for))
    except InvalidResearchParameter as exc:
        raise OperationError('invalid_params', str(exc)) from exc
    except OperationError:
        # Already structured — pass through so MCP/job_worker emits a clean
        # error envelope instead of background_job_exception.
        raise
    except AgiApprovalRequired as exc:
        from .agi_access import _approval_error

        raise _approval_error("reading the registered genome") from exc
    except FileNotFoundError as exc:
        # A required path artifact is missing. Most often this is the
        # Active Genome Index ClinVar match file or an evidence db that hasn't been
        # materialized yet. Surface it as a structured error so agents know
        # which file to produce.
        raise OperationError("needs_file", f"required file not found: {exc}") from exc
    except SnapshotChanged as exc:
        raise OperationError("active_genome_index_snapshot_changed", str(exc)) from exc
    except CappedCallset as exc:
        raise OperationError(
            "active_genome_index_incomplete", str(exc),
            details={
                "agi_record_limit": exc.limit,
                "next_actions": [{"action": "parse_complete_source", "operation": "genomi.parse_source"}],
            },
        ) from exc
    except MultipleSamples as exc:
        raise OperationError(
            "out_of_scope_for_input", str(exc),
            details={
                "coverage_state": "out_of_scope_for_input",
                "agi_sample_count": exc.count,
                "next_actions": [{"action": "request_single_sample_source", "operation": "genomi.parse_source"}],
            },
        ) from exc
    except AgiBuildMismatch as exc:
        raise OperationError(
            "out_of_scope_for_input", str(exc),
            details={
                "coverage_state": "out_of_scope_for_input",
                "requested_genome_build": exc.requested,
                "agi_genome_build": exc.actual,
                "next_actions": [{"action": "verify_coordinates_on_active_genome_build", "genome_build": exc.actual}],
            },
        ) from exc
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
    except _ActiveGenomeIndexNeedsMigration as exc:
        raise OperationError(
            "active_genome_index_needs_migration", str(exc),
            details={"next_actions": [{
                "operation": "active_genome_index.migrate", "params": {"agi_snapshot_id": exc.agi_snapshot_id},
            }]},
        ) from exc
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
    from ...evidence import envelope as _env

    try:
        result["evidence_envelope"] = _env.derive_default_envelope(name, result)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        result["evidence_envelope"] = _env.not_assessed(
            operation=name, reason="incomplete_evidence_contract",
            guidance=["incomplete_evidence_contract:withhold_interpretation"],
        )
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
