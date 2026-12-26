from __future__ import annotations

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed
from ...capabilities.analytical_grounding import analytical_grounding
from ...capabilities.gwas import gwas
from ...capabilities.phenotype import gene_identification, phenotype, targets
from ...capabilities.research import intent_research
from ...evidence.store.sample_scope import SampleEvidenceScope
from ...retrieval import semantic as retrieval_semantic
from ...runtime import context as runtime_context
from ...runtime.libraries import manager as library_manager
from ...runtime.paths import shared_evidence_db_path
from . import clinvar_library_gap
from .agi_access import require_session_access, resolve_agi_record
from .coerce import (
    _bool,
    _int,
    _list_dict,
    _list_str,
    _optional_path,
    _path,
    _risk_include_active,
    _str,
    _with_context,
)
from .errors import JsonObject, OperationError
from .gather_context import gather_context


def _population_fetch(params: JsonObject) -> JsonObject:
    from ...capabilities.clinvar import static_annotation
    from ...evidence import envelope
    from ...evidence.gnomad_dataset import canonical_allele, population_dataset

    try:
        allele = canonical_allele(_str(params, "chrom"), _int(params, "pos"), _str(params, "ref"), _str(params, "alt"))
        dataset = population_dataset(_str(params, "genome_build", "GRCh38"), params.get("dataset"))
    except ValueError as exc:
        raise OperationError("invalid_params", str(exc)) from exc
    resolved = _with_context(params, db=True, shared_db=True, genome_build=True)

    result = static_annotation.fetch_static_population(
        _path(resolved, "db"), *allele,
        shared_evidence_db=_optional_path(resolved, "shared_db"),
        sync_shared=_bool(resolved, "sync_shared", True),
        dataset=dataset,
        genome_build=_str(resolved, "genome_build", "GRCh38"),
        api_url=_str(resolved, "api_url", library_manager.api_base("gnomad")),
        force=False,
    )
    # A cached, explicit null has the same scope and meaning as the live response.
    details = {
        "operation": "gnomad.fetch_population_frequency",
        "query_scope": {**result["query"], "dataset": dataset},
        "observations": {"status": result["status"], **result["summary"]},
        "coverage": envelope._coverage(consulted_sources=[dataset]),
    }
    if result["found"] is False:
        result["evidence_envelope"] = envelope.empty_consulted_scope(**details)
    elif result["found"] is True:
        result["evidence_envelope"] = envelope.evidence_present(
            **details, answer_readiness=envelope.SCOPED_ANSWER_ONLY,
        )
    return result


def _evidence_gather_allele(params: JsonObject) -> JsonObject:
    operation = "variant.gather_allele_context"
    with gather_context(params, operation=operation, need=ActiveGenomeIndexNeed.REFERENCE) as (resolved, scope, gap):
        if gap:
            return gap
        genome_build = _str(resolved, "genome_build", "GRCh38")
        result = intent_research.gather_allele_context(
            _path(resolved, "db"),
            _str(resolved, "chrom"),
            _int(resolved, "pos"),
            _str(resolved, "ref"),
            _str(resolved, "alt"),
            matches=_optional_path(resolved, "matches"),
            sample_scope=scope,
            genome_build=genome_build,
            population_source=resolved.get("population_source"),
            population=resolved.get("population"),
        )
        if personal_pred := _personal_allele_prediction(scope, resolved, genome_build):
            result["personal_effect_prediction"] = personal_pred
        return clinvar_library_gap.with_clinvar_library_state(
            result, operation=operation, genome_build=genome_build, sample_scope=scope,
        )


def _personal_allele_prediction(
    scope: SampleEvidenceScope, resolved: JsonObject, genome_build: str,
) -> JsonObject | None:
    """Use the same approved revision as the other allele observations."""
    if scope.public_only or not scope.agi_id or genome_build != "GRCh38":
        return None
    from ...capabilities.variant.effect_prediction import personal_store

    run = resolve_agi_record(agi_id=scope.agi_id, require_approved=True)
    if not run or not run.get("work_dir") or run.get("agi_snapshot_id") != scope.agi_snapshot_id:
        return None
    return personal_store.lookup_allele_prediction(
        run["work_dir"],
        _str(resolved, "chrom"),
        _int(resolved, "pos"),
        _str(resolved, "ref"),
        _str(resolved, "alt"),
        agi_snapshot_id=scope.agi_snapshot_id,
        agi_origin_snapshot_id=run.get("agi_origin_snapshot_id"),
    )


def _evidence_gather_gene(params: JsonObject) -> JsonObject:
    operation = "variant.gather_gene_context"
    with gather_context(params, operation=operation, need=ActiveGenomeIndexNeed.VARIANT) as (resolved, scope, gap):
        if gap:
            return gap
        genome_build = _str(resolved, "genome_build", "GRCh38")
        result = intent_research.gather_gene_context(
            _path(resolved, "db"),
            _str(resolved, "gene"),
            matches=_optional_path(resolved, "matches"),
            sample_scope=scope,
            genome_build=genome_build,
        )
        return clinvar_library_gap.with_clinvar_library_state(
            result, operation=operation, genome_build=genome_build, sample_scope=scope,
        )


def _risk_investigate(params: JsonObject) -> JsonObject:
    operation = "phenotype.plan_risk_investigation"
    if params.get("include_active_genome_index") is False and params.get("matches"):
        raise OperationError(
            "invalid_params",
            "Remove matches for a public investigation or allow the selected genome to use its matches.",
            details={"invalid_params": ["include_active_genome_index", "matches"]},
        )
    if _risk_include_active(params):
        require_session_access("reading parsed Active Genome Index artifacts for risk investigation")
        with gather_context(
            params, operation=operation, need=ActiveGenomeIndexNeed.VARIANT, require_agi=True,
        ) as (resolved, scope, gap):
            if not resolved.get("matches"):
                raise OperationError(
                    "missing_context",
                    "Provide matches or select an Active Genome Index with ClinVar matches before using active genome evidence for risk investigation.",
                )
            if gap:
                return gap
            return _risk_context(resolved, scope)
    resolved = dict(params)
    if not resolved.get("db"):
        resolved["db"] = str(shared_evidence_db_path())
    resolved.setdefault("genome_build", "GRCh38")
    scope = SampleEvidenceScope()
    if gap := clinvar_library_gap.stale_context(resolved, operation=operation, sample_scope=scope):
        return gap
    return _risk_context(resolved, scope)


def _risk_context(resolved: JsonObject, research_scope: SampleEvidenceScope) -> JsonObject:
    approved_agi = runtime_context.active_agi_record()
    return intent_research.risk_investigation_context(
        _path(resolved, "db"),
        question=resolved.get("question"),
        investigation_type=_str(resolved, "investigation_type", "auto"),
        gene=resolved.get("gene"),
        genes=_list_str(resolved, "genes"),
        condition=resolved.get("condition"),
        topic=resolved.get("topic"),
        matches=_optional_path(resolved, "matches"),
        research_scope=research_scope,
        requires_db=(
            not research_scope.private_store and _path(resolved, "db").resolve() != shared_evidence_db_path().resolve()
        ),
        genome_build=_str(resolved, "genome_build", "GRCh38"),
        limit=_int(resolved, "limit", 25),
        search_stored_research=_bool(resolved, "search_stored_research", True),
        approved_agi_source_kind=(
            str(approved_agi.get("agi_source_kind") or "") or None
            if isinstance(approved_agi, dict) and runtime_context.agi_access_approved(approved_agi)
            else None
        ),
    )


def _phenotype_normalize(params: JsonObject) -> JsonObject:
    result = phenotype.normalize_phenotypes(
        text=params.get("text") or params.get("phenotype_text"),
        terms=_list_str(params, "terms") or _list_str(params, "phenotypes"),
        hpo_ids=_list_str(params, "hpo_ids"),
        semantic_context=params.get("semantic_context"),
    )
    if result["status"] == "no_phenotype_terms":
        raise OperationError("invalid_params", "text, terms, or hpo_ids must name at least one phenotype")
    return result


def _pathway_retrieve_member_genes(params: JsonObject) -> JsonObject:
    return analytical_grounding.retrieve_pathway_member_genes(
        pathway_id_or_name=params.get("pathway_id_or_name"),
        pathway_id=params.get("pathway_id"),
        pathway_name=params.get("pathway_name"),
        source=params.get("source"),
        species=params.get("species"),
        limit=_int(params, "limit", 500),
        reactome_api_base=_str(params, "reactome_api_base", library_manager.api_base("reactome")),
        kegg_api_base=_str(params, "kegg_api_base", library_manager.api_base("kegg")),
        msigdb_gmt=_optional_path(params, "msigdb_gmt"),
        msigdb_gmt_url=params.get("msigdb_gmt_url"),
        msigdb_version=params.get("msigdb_version"),
        semantic_context=params.get("semantic_context"),
    )


def _cell_type_retrieve_canonical_markers(params: JsonObject) -> JsonObject:
    return analytical_grounding.retrieve_canonical_markers(
        cell_type_id_or_name=params.get("cell_type_id_or_name"),
        cell_type_id=params.get("cell_type_id"),
        cell_type_name=params.get("cell_type_name"),
        source=params.get("source"),
        species=params.get("species"),
        marker_table=_optional_path(params, "marker_table"),
        limit=_int(params, "limit", 100),
        hpa_api_base=_str(params, "hpa_api_base", library_manager.api_base("hpa")),
        hpa_download_base=library_manager.source_url("hpa"),
        semantic_context=params.get("semantic_context"),
    )


def _region_retrieve_feature_annotation(params: JsonObject) -> JsonObject:
    return analytical_grounding.retrieve_region_feature_annotation(
        chrom=params.get("chrom"),
        start=params.get("start"),
        end=params.get("end"),
        assembly=params.get("assembly"),
        region=params.get("region"),
        gencode_gtf=_optional_path(params, "gencode_gtf"),
        encode_ccre_bed=_optional_path(params, "encode_ccre_bed"),
        limit=_int(params, "limit", 100),
    )


def _disease_compare_phenotype_evidence(params: JsonObject) -> JsonObject:
    classifications = _list_str(params, "classifications")
    if "classifications" in params and (
        not classifications or not set(classifications) <= set(phenotype.PRIMARY_GENE_DISEASE_CLASSIFICATIONS)
    ):
        raise OperationError("invalid_params", "Specify Definitive, Strong or both for primary disease candidates.")
    resolved = _with_context(params, db=True, allow_shared_db_without_vcf=True)
    return phenotype.compare_disease_phenotype_evidence(
        _path(resolved, "db"),
        phenotype_text=resolved.get("phenotype_text") or resolved.get("text"),
        phenotypes=_list_str(resolved, "phenotypes") or _list_str(resolved, "terms"),
        hpo_ids=_list_str(resolved, "hpo_ids"),
        candidate_diseases=_list_str(resolved, "candidate_diseases") or _list_str(resolved, "diseases"),
        genes=_list_str(resolved, "genes") or _list_str(resolved, "gene_symbols"),
        source_records=_list_dict(resolved, "source_records"),
        search_stored_research=_bool(resolved, "search_stored_research", True),
        use_hpo_annotations=_bool(resolved, "use_hpo_annotations", True),
        hpo_disease_file=_optional_path(resolved, "hpo_disease_file"),
        use_primary_gene_disease=_bool(resolved, "use_primary_gene_disease", True),
        gencc_file=_optional_path(resolved, "gencc_file"),
        classifications=classifications,
        limit=_int(resolved, "limit", 25),
        semantic_context=resolved.get("semantic_context"),
    )


def _gene_retrieve_primary_disease_associations(params: JsonObject) -> JsonObject:
    semantic = retrieval_semantic.parse_semantic_context(params.get("semantic_context"))
    genes = _list_str(params, "genes") or _list_str(params, "gene_symbols") or _semantic_entity_texts(semantic, "gene")
    result = phenotype.retrieve_primary_gene_disease_associations(
        genes=genes,
        gencc_file=_optional_path(params, "gencc_file"),
        classifications=_list_str(params, "classifications"),
        limit=_int(params, "limit", 100),
    )
    if semantic.has_hints:
        matched_genes = {str(gene).upper() for gene in genes}
        term_matches = [
            {
                "text": str(entity.get("text") or ""),
                "status": "hit",
                "match_type": "used_as_exact_gene_lookup",
                "source": "GenCC submissions",
            }
            for entity in semantic.host_entities
            if str(entity.get("type") or "").casefold() == "gene"
            and str(entity.get("text") or "").upper() in matched_genes
        ]
        result["semantic_context"] = retrieval_semantic.term_usage_payload(
            semantic,
            term_matches=term_matches,
            streams=retrieval_semantic.retrieval_streams(
                raw_query=semantic.raw_query,
                host_terms=[str(entity.get("text") or "") for entity in semantic.host_entities if str(entity.get("type") or "").casefold() == "gene"],
                exact_ids=genes,
                source_native_filters=genes,
            ),
        )
    return result


def _semantic_entity_texts(semantic: retrieval_semantic.SemanticContext, *entity_types: str) -> list[str]:
    allowed = {item.casefold() for item in entity_types}
    return [
        str(entity.get("text") or "").strip()
        for entity in semantic.host_entities
        if str(entity.get("type") or "").strip().casefold() in allowed
        and str(entity.get("text") or "").strip()
    ]


def _first_semantic_entity_text(semantic: retrieval_semantic.SemanticContext, *entity_types: str) -> str | None:
    texts = _semantic_entity_texts(semantic, *entity_types)
    return texts[0] if texts else None


def _with_simple_semantic_lookup_usage(
    result: JsonObject,
    semantic: retrieval_semantic.SemanticContext,
    selected_values: list[str | None],
    *,
    source: str,
) -> JsonObject:
    if not semantic.has_hints:
        return result
    matched = [value for value in selected_values if value]
    if not _result_has_source_records(result):
        matched = []
    result["semantic_context"] = retrieval_semantic.term_usage_payload(
        semantic,
        term_matches=retrieval_semantic.matched_terms(
            semantic,
            matched,
            match_type="matched_source_lookup_result",
            source=source,
        ),
        streams=retrieval_semantic.retrieval_streams(
            raw_query=semantic.raw_query,
            host_terms=retrieval_semantic.search_terms(semantic),
            source_native_filters=[value for value in selected_values if value],
        ),
    )
    return result


def _result_has_source_records(value: object) -> bool:
    if isinstance(value, dict):
        summary = value.get("summary")
        if isinstance(summary, dict):
            for key, item in summary.items():
                if key.endswith("_count") and isinstance(item, int) and item > 0:
                    return True
        for key, item in value.items():
            if key in {"raw_records", "query", "summary", "semantic_context"}:
                continue
            if isinstance(item, list) and item and (
                key.endswith("records")
                or key.endswith("annotations")
                or key.endswith("rows")
                or key in {"guidelines", "labels", "associations"}
            ):
                return True
            if _result_has_source_records(item):
                return True
    return False


def _trait_retrieve_gene_records(params: JsonObject) -> JsonObject:
    return gene_identification.retrieve_trait_gene_records(
        trait=_str(params, "trait"),
        genes=_list_str(params, "genes"),
        minimum_clinical_stage=_str(params, "minimum_clinical_stage", "PHASE_2"),
        opentargets_api_url=_str(params, "opentargets_api_url", gene_identification.OPENTARGETS_GRAPHQL_API_URL),
        limit=_int(params, "limit", 25),
        semantic_context=params.get("semantic_context"),
    )


def _gwas_compare_variant_context(params: JsonObject) -> JsonObject:
    return intent_research.compare_gwas_variant_context(
        _str(params, "phenotype"),
        _list_str(params, "variants"),
        association_limit=_int(params, "association_limit", 200),
        api_url=params.get("api_url"),
        semantic_context=params.get("semantic_context"),
    )


def _gwas_compare_trait_gene_evidence(params: JsonObject) -> JsonObject:
    evidence_intent = _str(params, "evidence_intent", gwas.GWAS_GENE_FIELD_EVIDENCE_INTENT)
    if evidence_intent != gwas.GWAS_GENE_FIELD_EVIDENCE_INTENT:
        raise OperationError(
            "invalid_params",
            f"evidence_intent must be {gwas.GWAS_GENE_FIELD_EVIDENCE_INTENT!r}",
        )
    return gene_identification.compare_gwas_catalog_gene_evidence(
        _str(params, "phenotype"),
        _list_str(params, "genes"),
        api_url=_str(params, "api_url", gwas.GWAS_CATALOG_V2_API_URL),
        association_limit=_int(params, "association_limit", 25),
        task_text=params.get("task_text") or params.get("question") or params.get("text"),
        evidence_intent=evidence_intent,
        semantic_context=params.get("semantic_context"),
    )


def _drug_compare_target_evidence(params: JsonObject) -> JsonObject:
    resolved = _with_context(params, db=True, allow_shared_db_without_vcf=True)
    return gene_identification.compare_drug_target_gene_evidence(
        _path(resolved, "db"),
        drug=resolved.get("drug"),
        drug_class=resolved.get("drug_class"),
        indication=resolved.get("indication") or resolved.get("phenotype"),
        mechanism=resolved.get("mechanism"),
        genes=_list_str(resolved, "genes"),
        source_records=_list_dict(resolved, "source_records"),
        search_stored_research=_bool(resolved, "search_stored_research", True),
        limit=_int(resolved, "limit", 25),
        semantic_context=resolved.get("semantic_context"),
    )


def _disease_retrieve_clinical_drug_targets(params: JsonObject) -> JsonObject:
    return targets.retrieve_disease_clinical_drug_targets(
        disease=params.get("disease"),
        disease_id=params.get("disease_id"),
        genes=_list_str(params, "genes"),
        mode=_str(params, "mode", "records"),
        minimum_clinical_stage=_str(params, "minimum_clinical_stage", "PHASE_2"),
        api_url=_str(params, "opentargets_api_url", targets.OPENTARGETS_GRAPHQL_API_URL),
        limit=_int(params, "limit", 25),
        semantic_context=params.get("semantic_context"),
    )


def _phenotype_compare_gene_hpo_evidence(params: JsonObject) -> JsonObject:
    resolved = _with_context(params, db=True, allow_shared_db_without_vcf=True)
    phenotype_text = resolved.get("phenotype") or resolved.get("phenotype_text") or resolved.get("text")
    return gene_identification.compare_phenotype_annotation_gene_evidence(
        _path(resolved, "db"),
        phenotype_text=phenotype_text,
        phenotypes=_list_str(resolved, "phenotypes") or _list_str(resolved, "terms"),
        hpo_ids=_list_str(resolved, "hpo_ids"),
        condition=resolved.get("condition"),
        genes=_list_str(resolved, "genes"),
        source_records=_list_dict(resolved, "source_records"),
        search_stored_research=_bool(resolved, "search_stored_research", True),
        use_hpo_annotations=_bool(resolved, "use_hpo_annotations", True),
        hpo_gene_file=_optional_path(resolved, "hpo_gene_file"),
        limit=_int(resolved, "limit", 25),
        semantic_context=resolved.get("semantic_context"),
    )
