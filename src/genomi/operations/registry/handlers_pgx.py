from __future__ import annotations

from pathlib import Path
from collections.abc import Callable

from ...capabilities.ancestry import pca as ancestry_pca
from ...capabilities.ancestry import policy as ancestry_policy
from ...runtime.libraries import manager as library_manager
from ...capabilities.pharmacogenomics import (
    clinpgx,
    fda_pgx,
    pgx_outside_calls,
    pgx_requirements,
    pgxdb,
    pharmcat,
)
from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed
from ...capabilities.pharmacogenomics import review as pgx
from ...retrieval import semantic as retrieval_semantic
from ...runtime.paths import shared_evidence_db_path
from .agi_access import open_agi
from .coerce import (
    approved_research_owner,
    _bool,
    _pgx_include_active,
    _int,
    _str,
    _with_context,
)
from .errors import JsonObject
from .handlers_evidence_phenotype import (
    _first_semantic_entity_text,
    _with_simple_semantic_lookup_usage,
)


def _pgx_lookup(params: JsonObject) -> JsonObject:
    semantic = retrieval_semantic.parse_semantic_context(params.get("semantic_context"))
    drug = params.get("drug") or _first_semantic_entity_text(semantic, "drug", "medication")
    gene = params.get("gene") or _first_semantic_entity_text(semantic, "gene")
    rsid = params.get("rsid") or _first_semantic_entity_text(semantic, "rsid", "variant")
    result = pgxdb.lookup_pgxdb(
        drug=drug,
        atc_code=params.get("atc_code"),
        drugbank_id=params.get("drugbank_id"),
        rsid=rsid,
        variant_marker=params.get("variant_marker"),
        gene=gene,
        include_raw_records=_bool(params, "include_raw_records", False),
        limit=_int(params, "limit", 25),
        api_url=params.get("api_url"),
    )
    return _with_simple_semantic_lookup_usage(result, semantic, [drug, gene, rsid], source="PGxDB")


def _pgx_gene_requirements(params: JsonObject) -> JsonObject:
    semantic = retrieval_semantic.parse_semantic_context(params.get("semantic_context"))
    gene = params.get("gene") or _first_semantic_entity_text(semantic, "gene")
    return pgx_requirements.pharmacogene_requirements(gene=gene)


def _clinpgx_lookup(params: JsonObject) -> JsonObject:
    semantic = retrieval_semantic.parse_semantic_context(params.get("semantic_context"))
    drug = params.get("drug") or _first_semantic_entity_text(semantic, "drug", "medication")
    gene = params.get("gene") or _first_semantic_entity_text(semantic, "gene")
    rsid = params.get("rsid") or _first_semantic_entity_text(semantic, "rsid", "variant")
    result = clinpgx.lookup_clinpgx(
        drug=drug,
        gene=gene,
        rsid=rsid,
        chemical_id=params.get("chemical_id"),
        gene_id=params.get("gene_id"),
        variant_id=params.get("variant_id"),
        guideline_source=params.get("guideline_source"),
        include_clinical_annotations=_bool(params, "include_clinical_annotations", True),
        include_labels=_bool(params, "include_labels", True),
        include_raw_records=_bool(params, "include_raw_records", False),
        limit=_int(params, "limit", 10),
        api_url=params.get("api_url"),
    )
    return _with_simple_semantic_lookup_usage(result, semantic, [drug, gene, rsid], source="ClinPGx")


def _fda_pgx_lookup(params: JsonObject) -> JsonObject:
    semantic = retrieval_semantic.parse_semantic_context(params.get("semantic_context"))
    drug = params.get("drug") or _first_semantic_entity_text(semantic, "drug", "medication")
    gene = params.get("gene") or _first_semantic_entity_text(semantic, "gene")
    result = fda_pgx.lookup_fda_pgx(
        drug=drug,
        gene=gene,
        source=_str(params, "source", "all"),
        include_raw_rows=_bool(params, "include_raw_rows", False),
        limit=_int(params, "limit", 25),
        biomarkers_url=params.get("biomarkers_url"),
        associations_url=params.get("associations_url"),
    )
    return _with_simple_semantic_lookup_usage(result, semantic, [drug, gene], source="FDA PGx tables")


def _pgx_medication_review(params: JsonObject) -> JsonObject:
    include_active_supplied = "include_active_genome_index" in params
    include_active_requested = (
        _bool(params, "include_active_genome_index", False)
        if include_active_supplied
        else _pgx_include_active(params)
    )
    personal_context_requested = (
        any(params.get(key) for key in ("agi_path", "db", "matches"))
        or include_active_requested
        or _bool(params, "include_known_active_genome_indexes", False)
    )
    ancestry_context_provider: Callable[[], JsonObject] | None = None
    if personal_context_requested:
        # Auth-gate the personal context centrally (raises approval_required for
        # a selected-but-unapproved AGI). The medication review reads the AGI
        # only indirectly via variant_lookup, so need=NONE is enough here.
        reader = open_agi(need=ActiveGenomeIndexNeed.NONE, action="reading parsed Active Genome Index artifacts", params=params)
        resolved = _with_context(params, db=True, shared_db=True, genome_build=True, allow_shared_db_without_vcf=False)
        resolved.setdefault("agi_path", str(reader.agi_path))
        ancestry_context_provider = _pgx_ancestry_context_provider(
            params=params,
            genome_build=_str(resolved, "genome_build", "GRCh38"),
        )
    else:
        resolved = dict(params)
        resolved.setdefault("shared_db", str(shared_evidence_db_path()))
    return pgx.review_medication_interaction(
        drug=_str(resolved, "drug", ""),
        gene=resolved.get("gene"),
        rsid=resolved.get("rsid"),
        atc_code=resolved.get("atc_code"),
        drugbank_id=resolved.get("drugbank_id"),
        indication=resolved.get("indication"),
        dose=resolved.get("dose"),
        current_medications=resolved.get("current_medications"),
        allergies_or_contraindications=resolved.get("allergies_or_contraindications"),
        known_genotype=resolved.get("known_genotype"),
        known_diplotype=resolved.get("known_diplotype"),
        known_phenotype=resolved.get("known_phenotype"),
        known_activity_score=resolved.get("known_activity_score"),
        known_pgx_source=resolved.get("known_pgx_source"),
        source_sample_pgx_row_id=resolved.get("source_sample_pgx_row_id"),
        genome_build=_str(resolved, "genome_build", "GRCh38"),
        db=resolved.get("db"),
        shared_db=resolved.get("shared_db"),
        research_agi_id=approved_research_owner(resolved) if personal_context_requested else None,
        public_research_only=not include_active_requested,
        include_active_genome_index=_bool(resolved, "include_active_genome_index", bool(resolved.get("db") or resolved.get("agi_path"))),
        include_known_active_genome_indexes=_bool(resolved, "include_known_active_genome_indexes", False),
        include_stored_research=_bool(resolved, "include_stored_research", True),
        include_record_research_payloads=_bool(resolved, "include_record_research_payloads", False),
        has_active_genome_index_context=bool(resolved.get("agi_path")),
        limit=_int(resolved, "limit", 10),
        clinpgx_api_url=resolved.get("clinpgx_api_url"),
        pgxdb_api_url=resolved.get("pgxdb_api_url"),
        fda_biomarkers_url=resolved.get("fda_biomarkers_url"),
        fda_associations_url=resolved.get("fda_associations_url"),
        semantic_context=resolved.get("semantic_context"),
        ancestry_context_provider=ancestry_context_provider,
    )


def _pgx_ancestry_context_provider(*, params: JsonObject, genome_build: str) -> Callable[[], JsonObject]:
    """Read the ancestry capability's reference-panel context for HLA tag validity.

    A tag SNP stands in for an HLA allele only in the populations where the
    linkage was shown, so the review needs the sample's own reference-panel
    context rather than a self-reported label. The panel is an optional
    library: when it is not installed the context stays unavailable and the tag
    result is reported without a population-validity claim.
    """

    def provider() -> JsonObject:
        build = ancestry_policy.normalize_build(genome_build)
        if build not in ancestry_policy.SUPPORTED_BUILDS:
            return {"status": "unsupported_genome_build", "genome_build": build}
        panel_policy = ancestry_policy.panel_for_build(build)
        if not library_manager.status(panel_policy.library)["installed"]:
            return {
                "status": "requires_library_install",
                "library": panel_policy.library,
                "operation": "ancestry.estimate_population_context",
            }
        agi_reader = open_agi(
            need=ActiveGenomeIndexNeed.REFERENCE,
            action="reading reference-panel ancestry context for an HLA tag-SNP proxy",
            params=params,
        )
        result = ancestry_pca.estimate_population_context(agi_reader, genome_build=build)
        groups = result.get("nearest_reference_groups") or []
        superpopulation = next(
            (group for group in groups if isinstance(group, dict) and group.get("group_type") == "superpopulation"),
            {},
        )
        sample_qc = result.get("sample_qc") if isinstance(result.get("sample_qc"), dict) else {}
        return {
            "status": result.get("status"),
            "operation": "ancestry.estimate_population_context",
            "reference_superpopulation": superpopulation.get("label"),
            "marker_overlap_quality": sample_qc.get("marker_overlap_quality"),
            "label_scope": superpopulation.get("label_scope"),
        }

    return provider


def _pgx_pharmcat(params: JsonObject) -> JsonObject:
    reader = open_agi(need=ActiveGenomeIndexNeed.NONE, action="reading parsed Active Genome Index artifacts", params=params)
    resolved = dict(params)
    return pharmcat.run_pharmcat(
        agi_path=reader.agi_path,
        output_dir=resolved.get("output_dir"),
        base_filename=resolved.get("base_filename"),
        mode=_str(resolved, "mode", "auto"),
        pipeline_command=resolved.get("pipeline_command"),
        pharmcat_jar=resolved.get("pharmcat_jar"),
        java_command=resolved.get("java_command"),
        sample=resolved.get("sample"),
        sample_file=resolved.get("sample_file"),
        sample_metadata=resolved.get("sample_metadata"),
        outside_call_file=resolved.get("outside_call_file"),
        reporter_sources=resolved.get("reporter_sources"),
        research_mode=resolved.get("research_mode"),
        max_memory=resolved.get("max_memory"),
        max_concurrent_processes=resolved.get("max_concurrent_processes"),
        include_reporter_json=_bool(resolved, "include_reporter_json", True),
        include_calls_only_tsv=_bool(resolved, "include_calls_only_tsv", True),
        probe_version=_bool(resolved, "probe_version", True),
        dry_run=_bool(resolved, "dry_run", False),
        timeout_seconds=_int(resolved, "timeout_seconds", 7200),
    )


def _pgx_pharmcat_preflight(params: JsonObject) -> JsonObject:
    reader = open_agi(need=ActiveGenomeIndexNeed.NONE, action="reading parsed Active Genome Index artifacts", params=params)
    return pharmcat.pharmcat_preflight(agi_path=reader.agi_path)


def _pgx_pharmcat_import(params: JsonObject) -> JsonObject:
    from ...runtime.paths import genomi_data_root
    from .agi_access import require_session_access

    # PharmCAT results kept with a registered genome are that genome's data.
    stored = genomi_data_root().resolve(strict=False)
    for name in ("output_dir", "report_json", "calls_only_tsv", "match_json", "phenotype_json", "missing_pgx_positions_vcf"):
        if params.get(name) and Path(str(params[name])).expanduser().resolve(strict=False).is_relative_to(stored):
            require_session_access("reading PharmCAT results kept with the registered genome")
    return pharmcat.import_pharmcat_artifacts(
        output_dir=params.get("output_dir"),
        base_filename=params.get("base_filename"),
        report_json=params.get("report_json"),
        calls_only_tsv=params.get("calls_only_tsv"),
        match_json=params.get("match_json"),
        phenotype_json=params.get("phenotype_json"),
        missing_pgx_positions_vcf=params.get("missing_pgx_positions_vcf"),
    )


def _pgx_outside_call_validate(params: JsonObject) -> JsonObject:
    return pgx_outside_calls.validate_outside_call_file(
        params.get("outside_call_file"),
        max_rows=_int(params, "max_rows", 200),
    )


def _pgx_outside_call_prepare(params: JsonObject) -> JsonObject:
    return pgx_outside_calls.prepare_outside_call_file(
        params.get("caller_output_file"),
        caller_format=_str(params, "caller_format", "auto"),
        output_file=params.get("output_file"),
        sample=params.get("sample"),
        max_rows=_int(params, "max_rows", 200),
    )


def _pgx_pharmcat_status(params: JsonObject) -> JsonObject:
    return pharmcat.pharmcat_status(
        mode=_str(params, "mode", "auto"),
        pipeline_command=params.get("pipeline_command"),
        pharmcat_jar=params.get("pharmcat_jar"),
        java_command=params.get("java_command"),
        timeout_seconds=_int(params, "timeout_seconds", 15),
    )
