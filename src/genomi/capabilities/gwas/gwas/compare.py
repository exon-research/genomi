from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote

from ....coordinates import is_rsid
from ....evidence import envelope
from ....evidence.candidate_evidence import (
    EXACT_TRAIT_MATCH,
    apply_evidence_view,
    evidence_view,
)
from ....evidence.task_profiles import (
    GWAS_GENE_PRIORITIZATION,
    GWAS_VARIANT_PRIORITIZATION,
)
from ....retrieval import semantic as retrieval_semantic
from ....runtime.handoff import evidence_context
from .catalog_reads import read_gene_trait_associations, read_variant_associations, resolve_catalog_traits
from .constants import (
    GWAS_CATALOG_SOURCE_URL,
    GWAS_CATALOG_V2_API_URL,
    GWAS_GENE_FIELD_EVIDENCE_INTENT,
    GWAS_GENE_READ_SIZE,
    GWAS_MAX_ASSOCIATION_LIMIT,
    GWAS_MAX_EMITTED_ASSOCIATIONS,
)
from .parsing import (
    _association_record,
    _causal_gene_task_text,
    _dedupe_gene_records,
    _explicit_gwas_gene_field_task_text,
    _fetch_json,
    _gene_association_record,
)
from .phenotype_match import (
    _gwas_semantic_usage,
    _semantic_trait_queries,
)
from .ranking import (
    _candidate_matrix,
    _gene_candidate_matrix,
    _gene_selection_warnings,
    _selection_warnings,
)
from .text_utils import (
    _best_pvalue,
    _clean_text,
    _normalize_genes,
    _normalize_rsids,
    _pvalue_sort_value,
)


def _catalog_coverage(coverage_state: str, errors: list[dict[str, str]]) -> dict[str, list[str]]:
    return {
        "consulted": ["gwas_catalog"] if coverage_state != "source_unavailable" else [],
        "unavailable": ["gwas_catalog"] if errors else [],
    }


def compare_gwas_variant_evidence(
    phenotype: str,
    variants: Iterable[str],
    *,
    api_url: str = GWAS_CATALOG_V2_API_URL,
    association_limit: int = 200,
    timeout: int = 60,
    fetch_json: Callable[[str], dict[str, Any]] | None = None,
    semantic_context: object = None,
) -> dict[str, Any]:
    """Rank candidate rsIDs by GWAS Catalog associations for the requested phenotype.

    Each rsID's associations are read strongest first; for a variant with more
    associations than ``association_limit``, its associations for the
    phenotype's catalog traits are read as well.
    """
    normalized_phenotype = _clean_text(phenotype)
    if not normalized_phenotype:
        raise ValueError("phenotype is required")
    semantic = retrieval_semantic.parse_semantic_context(semantic_context)
    phenotype_queries = _semantic_trait_queries(semantic, normalized_phenotype)
    rsids = _normalize_rsids(variants)
    if not rsids:
        raise ValueError("at least one rsID variant is required")
    if not all(is_rsid(rsid) for rsid in rsids):
        reason = "Each candidate must be an rsID such as rs1801133. No variants were queried."
        return {
            "status": "invalid_rsid",
            "coverage_state": "out_of_scope_for_input",
            "empty_reason": reason,
            "evidence_envelope": envelope.not_assessed(
                operation="gwas.compare_variant_associations",
                reason=reason,
                query_scope={"phenotype": normalized_phenotype, "variants": rsids},
            ),
        }
    association_limit = _bounded_association_limit(association_limit)

    fetch = fetch_json or (lambda url: _fetch_json(url, timeout=timeout))
    api_base = api_url.rstrip("/")
    matches: list[dict[str, Any]] = []
    matches_by_variant: dict[str, list[dict[str, Any]]] = {}
    variant_summaries: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    resolved_trait_ids: list[str] | None = None

    def phenotype_trait_ids() -> list[str]:
        # The phenotype's catalog traits, resolved once and only when a variant
        # has more associations than one request returns.
        nonlocal resolved_trait_ids
        if resolved_trait_ids is None:
            resolved_trait_ids = [
                trait["efo_id"]
                for trait in resolve_catalog_traits(phenotype_queries, api_base=api_base, fetch=fetch, errors=errors)
            ]
        return resolved_trait_ids

    for rsid in rsids:

        def record(association: dict[str, Any], rsid: str = rsid) -> dict[str, Any]:
            return _association_record(rsid, association, normalized_phenotype, phenotype_queries=phenotype_queries)

        read = read_variant_associations(
            rsid,
            api_base=api_base,
            page_size=association_limit,
            trait_ids=phenotype_trait_ids,
            matches_phenotype=lambda association: record(association)["phenotype_match"]["score"] > 0,
            fetch=fetch,
            errors=errors,
        )
        url = read["queried_url"]
        associations = read["associations"]
        variant_matches = [record(association) for association in associations]
        matches_by_variant[rsid] = variant_matches
        scored_matches = [match for match in variant_matches if match["phenotype_match"]["score"] > 0]
        matches.extend(scored_matches)
        variant_summaries.append(
            {
                "variant": rsid,
                "queried_url": url,
                "association_count": len(associations),
                "catalog_association_count": read["catalog_association_count"],
                "phenotype_match_count": len(scored_matches),
                "best_pvalue": _best_pvalue(variant_matches),
                "best_phenotype_pvalue": _best_pvalue(scored_matches),
            }
        )

    ranked = sorted(
        matches,
        key=lambda match: (
            -int(match["phenotype_match"]["score"]),
            _pvalue_sort_value(match.get("pvalue")),
            match["variant"],
            match.get("association_id") or "",
        ),
    )
    top = ranked[0] if ranked else None
    emitted_ranked = ranked[:GWAS_MAX_EMITTED_ASSOCIATIONS]
    unread_variants = {str(error["variant"]) for error in errors if error.get("variant")}
    candidate_matrix = _candidate_matrix(rsids, matches_by_variant, unread_variants=unread_variants)
    selected_candidate = next((candidate for candidate in candidate_matrix if candidate["rank"] == 1), None)
    decision_policy = {
        "policy_id": "gwas_variant_candidate_matrix_v1",
        "ranking_order": [
            "evidence lane strength",
            "p-value inside the same evidence lane",
            "candidate identifier for deterministic tie-breaking",
        ],
        "rule": "Exact GWAS Catalog trait/source matches outrank nearby trait or pathway plausibility. P-value is a tie-breaker within the same evidence lane.",
    }
    warnings = _selection_warnings(selected_candidate, candidate_matrix)
    status = "completed"
    coverage_state = "data_returned"
    if errors and not ranked:
        # Nothing matched and part of the catalog was not read: not an empty result.
        status = "source_unavailable"
        coverage_state = "source_unavailable"
    elif not ranked:
        status = "no_matching_gwas_associations"
        coverage_state = "in_scope_empty"
    view = evidence_view(
        task_profile=GWAS_VARIANT_PRIORITIZATION,
        query={
            "phenotype": normalized_phenotype,
            "variants": rsids,
            "association_limit_per_variant": association_limit,
        },
        candidate_matrix=candidate_matrix,
        top_observed_candidate=selected_candidate,
        evidence_policy=decision_policy,
        warnings=warnings,
        coverage_state=coverage_state,
        source_coverage=_catalog_coverage(coverage_state, errors),
    )
    result = {
        "status": status,
        "source": {
            "id": "gwas_catalog",
            "title": "GWAS Catalog",
            "url": GWAS_CATALOG_SOURCE_URL,
            "api_url": api_base,
        },
        "query": {
            "phenotype": normalized_phenotype,
            "variants": rsids,
            "association_limit_per_variant": association_limit,
        },
        "summary": {
            "variant_count": len(rsids),
            "association_count": sum(int(item["association_count"]) for item in variant_summaries),
            "matched_association_count": len(ranked),
            "emitted_association_count": len(emitted_ranked),
            "ranked_associations_truncated": len(ranked) > len(emitted_ranked),
            "variants_with_phenotype_match": sum(1 for item in variant_summaries if item["phenotype_match_count"]),
            "top_variant": top["variant"] if top else None,
            "top_observed_candidate": selected_candidate["candidate_id"] if selected_candidate else None,
            "top_observed_support_level": selected_candidate["evidence_support_level"] if selected_candidate else "none",
        },
        "variant_summaries": variant_summaries,
        "task_profile": GWAS_VARIANT_PRIORITIZATION.to_dict(),
        "decision_policy": decision_policy,
        "top_association": top,
        "top_record_research_payload": top.get("record_research_payload") if top else None,
        "ranked_associations": emitted_ranked,
        "errors": errors,
    }
    if semantic.has_hints:
        result["query"]["semantic_trait_queries"] = phenotype_queries
        result["semantic_context"] = _gwas_semantic_usage(
            semantic,
            matched_records=ranked,
            exact_ids=rsids,
            source_filters=[normalized_phenotype],
        )
    apply_evidence_view(result, view, operation="gwas.compare_variant_associations")
    if top:
        result["evidence_context"] = evidence_context(
            "research",
            reason="GWAS association candidates are compared; record selected reviewed findings or gather genotype support before user-facing interpretation.",
        )
    return result


# Candidate genes are read from the catalog side by side; each read takes seconds.
_GENE_READ_WORKERS = 4


def _bounded_association_limit(association_limit: int) -> int:
    """The catalog page size a comparison reads; a size the catalog does not serve is refused."""

    limit = int(association_limit)
    if not 1 <= limit <= GWAS_MAX_ASSOCIATION_LIMIT:
        raise ValueError(f"association_limit must be between 1 and {GWAS_MAX_ASSOCIATION_LIMIT}")
    return limit


def compare_gwas_gene_evidence(
    phenotype: str,
    genes: Iterable[str],
    *,
    api_url: str = GWAS_CATALOG_V2_API_URL,
    association_limit: int = GWAS_GENE_READ_SIZE,
    timeout: int = 30,
    source_records: Iterable[dict[str, Any]] | None = None,
    fetch_json: Callable[[str], dict[str, Any]] | None = None,
    task_text: str | None = None,
    evidence_intent: str | None = None,
    semantic_context: object = None,
) -> dict[str, Any]:
    """Rank candidate genes by GWAS Catalog trait associations."""
    normalized_phenotype = _clean_text(phenotype)
    if not normalized_phenotype:
        raise ValueError("phenotype is required")
    semantic = retrieval_semantic.parse_semantic_context(semantic_context)
    phenotype_queries = _semantic_trait_queries(semantic, normalized_phenotype)
    candidate_genes = _normalize_genes(genes)
    if not candidate_genes:
        raise ValueError("at least one candidate gene is required")
    association_limit = _bounded_association_limit(association_limit)
    if _causal_gene_task_text(task_text) and not _explicit_gwas_gene_field_task_text(task_text):
        return _wrong_gwas_gene_evidence_regime(
            normalized_phenotype,
            candidate_genes,
            association_limit=association_limit,
            task_text=task_text,
            evidence_intent=evidence_intent,
        )
    errors: list[dict[str, str]] = []
    catalog_traits: list[dict[str, str]] = []
    gene_reads: list[dict[str, Any]] = []
    if source_records is not None:
        records = [
            _gene_association_record(
                record,
                normalized_phenotype,
                source_origin="provided_source_record",
                phenotype_queries=phenotype_queries,
            )
            for record in source_records
            if isinstance(record, dict)
        ]
        source_status = "provided_source_records"
        queried_url = None
    else:
        api_base = api_url.rstrip("/")
        fetch = fetch_json or (lambda url: _fetch_json(url, timeout=timeout))
        queried_url = f"{api_base}/efo-traits?efo_trait={quote(phenotype_queries[0])}&size=10"
        catalog_traits = resolve_catalog_traits(phenotype_queries, api_base=api_base, fetch=fetch, errors=errors)
        # The entries that name the phenotype are read; a phenotype the catalog
        # only has nearby entries for is read from those.
        read_traits = [trait for trait in catalog_traits if trait["trait_match"] == EXACT_TRAIT_MATCH] or catalog_traits
        with ThreadPoolExecutor(max_workers=_GENE_READ_WORKERS) as executor:
            gene_reads = list(
                executor.map(
                    lambda gene: read_gene_trait_associations(
                        gene, api_base=api_base, traits=read_traits, page_size=association_limit, fetch=fetch, errors=errors
                    ),
                    candidate_genes,
                )
            )
        queried_urls = [queried_url, *(url for read in gene_reads for url in read["queried_urls"])]
        records = _dedupe_gene_records(
            _gene_association_record(
                record,
                normalized_phenotype,
                source_origin="gwas_catalog_api",
                phenotype_queries=phenotype_queries,
            )
            for read in gene_reads
            for record in read["associations"]
        )
        source_status = "queried_gwas_catalog"
    unread_genes = {error["gene"] for error in errors if "gene" in error}
    if any("gene" not in error for error in errors):
        unread_genes.update(candidate_genes)
    matrix = _gene_candidate_matrix(candidate_genes, records, unread_genes=unread_genes)
    # The catalog's own count of each gene's associations for the read traits.
    catalog_counts = {read["gene"]: read["catalog_association_count"] for read in gene_reads}
    for candidate in matrix:
        if candidate["candidate_id"] in catalog_counts:
            candidate["catalog_association_count"] = catalog_counts[candidate["candidate_id"]]
    selected = next((candidate for candidate in matrix if candidate["rank"] == 1), None)
    decision_policy = {
        "policy_id": "gwas_gene_candidate_matrix_v1",
        "ranking_order": [
            "exact GWAS trait match with the candidate in the author-reported gene field",
            "nearby GWAS trait match with the candidate in the author-reported gene field",
            "exact GWAS trait match with the candidate in the mapped gene field",
            "nearby GWAS trait match with the candidate in the mapped gene field",
            "p-value within the same trait match and source gene field",
            "candidate identifier for deterministic tie-breaking",
        ],
        "rule": "This is GWAS Catalog gene-field evidence. Mapped-gene support is not causal-gene assignment; phenotype.retrieve_trait_gene_records retrieves native trait-to-gene evidence from integrated public sources.",
    }
    warnings = _gene_selection_warnings(selected, matrix)
    status = "completed"
    coverage_state = "data_returned"
    if errors and not any(row["score"] > 0 for row in matrix):
        status = "source_unavailable"
        coverage_state = "source_unavailable"
    elif not any(row["score"] > 0 for row in matrix):
        status = "no_matching_gwas_gene_associations"
        coverage_state = "in_scope_empty"
    view = evidence_view(
        task_profile=GWAS_GENE_PRIORITIZATION,
        query={
            "phenotype": normalized_phenotype,
            "genes": candidate_genes,
            "association_limit": association_limit,
        },
        candidate_matrix=matrix,
        top_observed_candidate=selected,
        evidence_policy=decision_policy,
        warnings=warnings,
        coverage_state=coverage_state,
        source_coverage=_catalog_coverage(coverage_state, errors) if source_records is None else {},
    )
    result = {
        "status": status,
        "source": {
            "id": "gwas_catalog",
            "title": "GWAS Catalog",
            "url": GWAS_CATALOG_SOURCE_URL,
            "api_url": api_url.rstrip("/"),
            "queried_url": queried_url,
            "queried_urls": queried_urls if source_records is None else [],
        },
        "query": {"phenotype": normalized_phenotype, "genes": candidate_genes, "association_limit": association_limit},
        "summary": {
            "gene_count": len(candidate_genes),
            "association_record_count": len(records),
            "source_status": source_status,
            "catalog_traits": catalog_traits,
            "gene_reads": [
                {key: read[key] for key in ("gene", "associations_read", "catalog_association_count")}
                for read in gene_reads
            ],
            "top_observed_candidate": selected["candidate_id"] if selected else None,
            "top_observed_support_level": selected["evidence_support_level"] if selected else "none",
        },
        "association_records": records[:GWAS_MAX_EMITTED_ASSOCIATIONS],
        "task_profile": GWAS_GENE_PRIORITIZATION.to_dict(),
        "decision_policy": decision_policy,
        "errors": errors,
        "routing_contract": {
            "evidence_intent": evidence_intent,
            "accepted_intent": GWAS_GENE_FIELD_EVIDENCE_INTENT,
            "not_for": ["causal_gene_at_locus", "effector_gene_selection", "drug_target_or_mechanism_selection"],
            "use_instead": "phenotype.retrieve_trait_gene_records",
        },
    }
    if semantic.has_hints:
        result["query"]["semantic_trait_queries"] = phenotype_queries
        result["semantic_context"] = _gwas_semantic_usage(
            semantic,
            matched_records=records,
            exact_ids=candidate_genes,
            source_filters=[normalized_phenotype],
        )
    apply_evidence_view(result, view, operation="gwas.compare_gene_associations")
    return result


def _wrong_gwas_gene_evidence_regime(
    phenotype: str,
    genes: list[str],
    *,
    association_limit: int,
    task_text: str | None,
    evidence_intent: str | None,
) -> dict[str, Any]:
    matrix = _gene_candidate_matrix(genes, [])
    decision_policy = {
        "policy_id": "gwas_gene_wrong_evidence_regime_v1",
        "ranking_order": [],
        "rule": (
            "The task wording asks for a causal, effector, target, or locus gene. "
            "GWAS Catalog reported/mapped gene fields are association annotations and should not be used as a causal-gene oracle."
        ),
    }
    warnings = [
        "wrong_evidence_regime:gwas_gene_fields_not_used_for_causal_gene_selection",
        "trait_gene_records_required:retrieve_native_trait_gene_evidence",
    ]
    view = evidence_view(
        task_profile=GWAS_GENE_PRIORITIZATION,
        query={"phenotype": phenotype, "genes": genes, "association_limit": association_limit, "task_text": task_text},
        candidate_matrix=matrix,
        top_observed_candidate=None,
        infer_top_observed_candidate=False,
        evidence_policy=decision_policy,
        warnings=warnings,
        coverage_state="out_of_scope_for_input",
        evidence_state="wrong_evidence_regime",
    )
    result = {
        "status": "wrong_evidence_regime",
        "coverage_state": "out_of_scope_for_input",
        "source": {
            "id": "gwas_catalog",
            "title": "GWAS Catalog",
            "url": GWAS_CATALOG_SOURCE_URL,
            "api_url": GWAS_CATALOG_V2_API_URL,
            "queried_url": None,
            "queried_urls": [],
        },
        "query": {"phenotype": phenotype, "genes": genes, "association_limit": association_limit},
        "summary": {
            "gene_count": len(genes),
            "association_record_count": 0,
            "source_status": "not_queried_wrong_evidence_regime",
            "top_observed_candidate": None,
            "top_observed_support_level": "none",
        },
        "association_records": [],
        "task_profile": GWAS_GENE_PRIORITIZATION.to_dict(),
        "decision_policy": decision_policy,
        "errors": [],
        "routing_hint": {
            "recommended_operation": "phenotype.retrieve_trait_gene_records",
            "reason": "causal or effector gene selection needs native trait-to-gene evidence, not GWAS Catalog gene-field rank alone",
            "minimum_params": {"phenotype": phenotype, "genes": genes, "task_text": task_text or ""},
        },
        "routing_contract": {
            "evidence_intent": evidence_intent,
            "accepted_intent": GWAS_GENE_FIELD_EVIDENCE_INTENT,
            "not_for": ["causal_gene_at_locus", "effector_gene_selection", "drug_target_or_mechanism_selection"],
            "use_instead": "phenotype.retrieve_trait_gene_records",
        },
    }
    apply_evidence_view(result, view, operation="gwas.compare_gene_associations")
    return result
