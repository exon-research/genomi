from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ....runtime.parameters.evidence import HIGH_P, MEDIUM_P
from ....evidence.candidate_evidence import (
    DIRECT_SOURCE_MATCH,
    EXACT_TRAIT_MATCH,
    LITERATURE_PLAUSIBILITY,
    NEARBY_TRAIT_MATCH,
    SAME_GENE_OR_LOCUS,
    answerability_for_lane,
    empty_lanes,
    evidence_support_level_for_score,
    lane,
)
from ....evidence.task_profiles import (
    GWAS_GENE_PRIORITIZATION,
    GWAS_VARIANT_PRIORITIZATION,
)
from .constants import GWAS_MAX_EMITTED_GENE_EVIDENCE
from .text_utils import _normalize_gene, _normalize_genes, _pvalue_sort_value


def _gene_candidate_matrix(
    genes: list[str], records: list[dict[str, Any]], *, unread_genes: Iterable[str] = ()
) -> list[dict[str, Any]]:
    candidates = [_gene_candidate_row(gene, records) for gene in genes]
    ranked = sorted(
        [candidate for candidate in candidates if candidate["score"] > 0],
        key=lambda candidate: (
            -float(candidate["score"]),
            candidate["best_trait_match"] != EXACT_TRAIT_MATCH,
            -int(candidate.get("source_gene_match_strength") or 0),
            _pvalue_sort_value(candidate["best_pvalue"]),
            candidate["candidate_id"].casefold(),
        ),
    )
    ranks = {candidate["candidate_id"]: index + 1 for index, candidate in enumerate(ranked)}
    selected = ranked[0] if ranked else None
    for candidate in candidates:
        candidate["rank"] = ranks.get(candidate["candidate_id"])
        if candidate["score"] <= 0 and candidate["candidate_id"] in unread_genes:
            candidate["answerability"] = "source_unavailable"
            candidate["why_not_selected"] = ["gwas_catalog_read_failed_for_gene:retry_before_comparing"]
        else:
            candidate["why_not_selected"] = _gene_why_not_selected(candidate, selected)
    return sorted(candidates, key=lambda candidate: (candidate["rank"] is None, candidate["rank"] or 10**9, candidate["candidate_id"].casefold()))


def _gene_candidate_row(gene: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    # Strongest first: the trait itself before a nearby trait, the author-reported
    # gene field before the mapped one, then p-value.
    supported = sorted(
        (
            record
            for record in records
            if gene.upper() in {item.upper() for item in record.get("genes") or []}
            and int(record["phenotype_match"]["score"]) > 0
        ),
        key=lambda record: (
            -_gene_lane_weight(record["phenotype_match"].get("evidence_lane")),
            -int(_source_gene_match(gene, record)["strength"]),
            _pvalue_sort_value(record.get("pvalue")),
            record.get("association_id") or "",
        ),
    )
    best_record = supported[0] if supported else None
    lanes = empty_lanes()
    score = 0.0
    best_lane = None
    best_trait_match = None
    best_pvalue = None
    source_gene_match = _empty_source_gene_match()
    if best_record:
        best_lane = best_trait_match = best_record["phenotype_match"].get("evidence_lane")
        source_gene_match = _source_gene_match(gene, best_record)
        score = _gene_lane_weight(best_lane)
        if best_lane == NEARBY_TRAIT_MATCH and source_gene_match.get("field") != "reported_genes":
            # A related trait naming the candidate only in a mapped or generic gene
            # field cannot outweigh the queried trait doing the same.
            field_lane = SAME_GENE_OR_LOCUS if source_gene_match.get("field") == "mapped_genes" else LITERATURE_PLAUSIBILITY
            score = min(score, _gene_lane_weight(field_lane))
        best_pvalue = best_record.get("pvalue")
        matched_text = best_record["phenotype_match"].get("matched_trait")
        source_id = best_record["study"].get("accession") or best_record.get("association_id")
        if best_lane:
            lanes[best_lane] = lane(
                best_lane,
                status="present",
                score=score,
                source="GWAS Catalog",
                matched_text=matched_text,
                source_id=source_id,
                note=best_record["phenotype_match"].get("reason"),
            )
        if best_lane == EXACT_TRAIT_MATCH and source_gene_match.get("field") == "reported_genes":
            best_lane = DIRECT_SOURCE_MATCH
            score = 1.0
            lanes[DIRECT_SOURCE_MATCH] = lane(
                DIRECT_SOURCE_MATCH,
                status="present",
                score=1.0,
                source="GWAS Catalog",
                matched_text=matched_text,
                source_id=source_id,
                note="candidate gene is named in an exact GWAS Catalog trait association",
            )
        elif best_lane == EXACT_TRAIT_MATCH and source_gene_match.get("field") == "mapped_genes":
            best_lane = SAME_GENE_OR_LOCUS
            score = _gene_lane_weight(best_lane)
            lanes[SAME_GENE_OR_LOCUS] = lane(
                SAME_GENE_OR_LOCUS,
                status="present",
                score=score,
                source="GWAS Catalog",
                matched_text=matched_text,
                source_id=source_id,
                note="candidate appears in the GWAS Catalog mapped gene field; this is locus/gene-field evidence, not causal assignment",
            )
        elif best_lane == EXACT_TRAIT_MATCH:
            best_lane = LITERATURE_PLAUSIBILITY
            score = _gene_lane_weight(best_lane)
            lanes[LITERATURE_PLAUSIBILITY] = lane(
                LITERATURE_PLAUSIBILITY,
                status="present",
                score=score,
                source="GWAS Catalog",
                matched_text=matched_text,
                source_id=source_id,
                note="candidate appears only in a generic GWAS Catalog gene field; this is weak association-source context",
            )
    return {
        "candidate_id": gene,
        "candidate_type": "gene_symbol",
        "rank": None,
        "score": score,
        "evidence_support_level": evidence_support_level_for_score(score),
        "answerability": answerability_for_lane(best_lane),
        "best_evidence_lane": best_lane,
        "best_trait_match": best_trait_match,
        "best_pvalue": best_pvalue,
        "source_gene_match": source_gene_match,
        "source_gene_match_strength": source_gene_match["strength"],
        "evidence_lanes": lanes,
        "supporting_evidence_count": len(supported),
        "supporting_evidence": [
            _gene_evidence_summary(record, candidate_gene=gene) for record in supported[:GWAS_MAX_EMITTED_GENE_EVIDENCE]
        ],
        "counter_evidence": [],
        "why_not_selected": [],
    }


def _gene_evidence_summary(record: dict[str, Any], *, candidate_gene: str | None = None) -> dict[str, Any]:
    source_gene_match = _source_gene_match(candidate_gene, record) if candidate_gene else _empty_source_gene_match()
    return {
        "source": "GWAS Catalog",
        "association_id": record.get("association_id"),
        "matched_trait": record["phenotype_match"].get("matched_trait"),
        "evidence_lane": record["phenotype_match"].get("evidence_lane"),
        "pvalue": record.get("pvalue"),
        "reported_genes": record.get("reported_genes") or [],
        "mapped_genes": record.get("mapped_genes") or [],
        "candidate_source_gene_match": {key: source_gene_match[key] for key in ("field", "strength", "meaning")},
        "study_accession": record["study"].get("accession"),
        "finding": record.get("finding"),
    }


def _source_gene_match(candidate_gene: str | None, record: dict[str, Any]) -> dict[str, Any]:
    candidate = _normalize_gene(candidate_gene)
    reported_genes = record.get("reported_genes") or []
    mapped_genes = record.get("mapped_genes") or []
    all_named_genes = record.get("genes") or []
    if not candidate:
        return _empty_source_gene_match(
            reported_genes=reported_genes,
            mapped_genes=mapped_genes,
            all_named_genes=all_named_genes,
        )
    if candidate in {_normalize_gene(gene) for gene in reported_genes}:
        return {
            "field": "reported_genes",
            "strength": 3,
            "matched_gene": candidate,
            "matched_names": _matching_gene_names(candidate, reported_genes),
            "reported_genes": reported_genes,
            "mapped_genes": mapped_genes,
            "all_named_genes": all_named_genes,
            "meaning": "candidate appears in the GWAS Catalog author-reported gene field",
        }
    if candidate in {_normalize_gene(gene) for gene in mapped_genes}:
        return {
            "field": "mapped_genes",
            "strength": 2,
            "matched_gene": candidate,
            "matched_names": _matching_gene_names(candidate, mapped_genes),
            "reported_genes": reported_genes,
            "mapped_genes": mapped_genes,
            "all_named_genes": all_named_genes,
            "meaning": "candidate appears in the GWAS Catalog mapped gene field",
        }
    if candidate in {_normalize_gene(gene) for gene in all_named_genes}:
        return {
            "field": "all_named_genes",
            "strength": 1,
            "matched_gene": candidate,
            "matched_names": _matching_gene_names(candidate, all_named_genes),
            "reported_genes": reported_genes,
            "mapped_genes": mapped_genes,
            "all_named_genes": all_named_genes,
            "meaning": "candidate appears only in a generic extracted gene field",
        }
    return _empty_source_gene_match(
        reported_genes=reported_genes,
        mapped_genes=mapped_genes,
        all_named_genes=all_named_genes,
    )


def _empty_source_gene_match(
    *,
    reported_genes: list[str] | None = None,
    mapped_genes: list[str] | None = None,
    all_named_genes: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "field": None,
        "strength": 0,
        "matched_gene": None,
        "matched_names": [],
        "reported_genes": reported_genes or [],
        "mapped_genes": mapped_genes or [],
        "all_named_genes": all_named_genes or [],
        "meaning": "candidate is not named in the source gene fields",
    }


def _matching_gene_names(candidate: str, genes: Iterable[Any]) -> list[str]:
    return _normalize_genes(gene for gene in genes if _normalize_gene(gene) == candidate)


def _gene_lane_weight(lane_name: str | None) -> float:
    if lane_name == EXACT_TRAIT_MATCH:
        return float(GWAS_GENE_PRIORITIZATION.ranking_weights[EXACT_TRAIT_MATCH])
    if lane_name == SAME_GENE_OR_LOCUS:
        return float(GWAS_GENE_PRIORITIZATION.ranking_weights[SAME_GENE_OR_LOCUS])
    if lane_name == NEARBY_TRAIT_MATCH:
        return float(GWAS_GENE_PRIORITIZATION.ranking_weights[NEARBY_TRAIT_MATCH])
    if lane_name == LITERATURE_PLAUSIBILITY:
        return float(GWAS_GENE_PRIORITIZATION.ranking_weights[LITERATURE_PLAUSIBILITY])
    return 0.0


def _gene_why_not_selected(candidate: dict[str, Any], selected: dict[str, Any] | None) -> list[str]:
    if not selected:
        return ["No candidate had supported GWAS Catalog trait evidence."]
    if candidate["candidate_id"] == selected["candidate_id"]:
        return []
    if candidate["score"] <= 0:
        return ["No GWAS Catalog trait association named this candidate gene for the requested phenotype."]
    if candidate["score"] < selected["score"]:
        return [f"Evidence lane {candidate['best_evidence_lane']} is weaker than selected lane {selected['best_evidence_lane']}."]
    if int(candidate.get("source_gene_match_strength") or 0) < int(selected.get("source_gene_match_strength") or 0):
        candidate_field = (candidate.get("source_gene_match") or {}).get("field") or "no source gene field"
        selected_field = (selected.get("source_gene_match") or {}).get("field") or "no source gene field"
        return [
            "Same evidence-lane strength as selected candidate, but weaker GWAS Catalog source gene field "
            f"({candidate_field} vs {selected_field})."
        ]
    if _pvalue_sort_value(candidate["best_pvalue"]) > _pvalue_sort_value(selected["best_pvalue"]):
        return ["Same evidence-lane strength as selected candidate, but weaker p-value."]
    return ["Ranked lower by deterministic candidate tie-breaker."]


def _gene_selection_warnings(selected_candidate: dict[str, Any] | None, candidate_matrix: list[dict[str, Any]]) -> list[str]:
    if not selected_candidate:
        return ["no_candidate_gene_with_gwas_phenotype_support:review_source_coverage"]
    if (selected_candidate.get("source_gene_match") or {}).get("field") == "mapped_genes":
        return ["selected_gene_from_mapped_gene_field:do_not_treat_as_causal_gene_evidence"]
    if selected_candidate["answerability"] != "direct_source_supported":
        return ["selected_gene_from_adjacent_gwas_trait:keep_lower_support"]
    direct_count = sum(1 for candidate in candidate_matrix if candidate["answerability"] == "direct_source_supported")
    if direct_count > 1:
        return ["multiple_candidate_genes_with_exact_gwas_trait_support:inspect_p_values_and_study_contexts"]
    return []


def _candidate_matrix(
    rsids: list[str],
    matches_by_variant: dict[str, list[dict[str, Any]]],
    *,
    unread_variants: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Rank the candidate rsIDs.

    ``unread_variants`` are rsIDs whose catalog read failed: one without a
    matched association was not assessed, which is not the same as unmatched.
    """

    unread = set(unread_variants)
    candidates = [_candidate_row(rsid, matches_by_variant.get(rsid, [])) for rsid in rsids]
    ranked = sorted(
        [candidate for candidate in candidates if candidate["score"] > 0],
        key=lambda candidate: (
            -float(candidate["score"]),
            _pvalue_sort_value(candidate["best_pvalue"]),
            candidate["candidate_id"].casefold(),
        ),
    )
    rank_by_candidate = {candidate["candidate_id"]: index + 1 for index, candidate in enumerate(ranked)}
    selected = ranked[0] if ranked else None
    for candidate in candidates:
        candidate["rank"] = rank_by_candidate.get(candidate["candidate_id"])
        if candidate["score"] <= 0 and candidate["candidate_id"] in unread:
            candidate["answerability"] = "source_unavailable"
            candidate["why_not_selected"] = [
                "GWAS Catalog could not be read for this variant, so its associations were not assessed."
            ]
        else:
            candidate["why_not_selected"] = _why_not_selected(candidate, selected)
    return sorted(candidates, key=lambda candidate: (candidate["rank"] is None, candidate["rank"] or 10**9, candidate["candidate_id"].casefold()))


def _candidate_row(rsid: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    supported = [record for record in records if int(record["phenotype_match"]["score"]) > 0]
    best_record = min(
        supported,
        key=lambda record: (
            -_lane_weight(record["phenotype_match"].get("evidence_lane")),
            _pvalue_sort_value(record.get("pvalue")),
            record.get("association_id") or "",
        ),
        default=None,
    )
    lanes = empty_lanes()
    score = 0.0
    best_lane = None
    best_pvalue = None
    supporting_evidence: list[dict[str, Any]] = []
    if best_record:
        best_lane = best_record["phenotype_match"].get("evidence_lane")
        score = _lane_weight(best_lane)
        best_pvalue = best_record.get("pvalue")
        source_id = best_record["study"].get("accession") or best_record.get("association_id")
        matched_text = best_record["phenotype_match"].get("matched_trait")
        if best_lane:
            lanes[best_lane] = lane(
                best_lane,
                status="present",
                score=score,
                source="GWAS Catalog",
                matched_text=matched_text,
                source_id=source_id,
                note=best_record["phenotype_match"].get("reason"),
            )
        if best_lane == EXACT_TRAIT_MATCH:
            lanes[DIRECT_SOURCE_MATCH] = lane(
                DIRECT_SOURCE_MATCH,
                status="present",
                score=1.0,
                source="GWAS Catalog",
                matched_text=matched_text,
                source_id=source_id,
                note="candidate has an exact source trait match in GWAS Catalog",
            )
        supporting_evidence = [_candidate_evidence_summary(record) for record in supported]
    answerability = answerability_for_lane(best_lane)
    support_axes = _variant_support_axes(best_record, best_lane, score)
    evidence_support_level = _minimum_support_level(axis.get("support_level") for axis in support_axes.values())
    return {
        "candidate_id": rsid,
        "candidate_type": "rsid",
        "rank": None,
        "score": score,
        "evidence_support_level": evidence_support_level,
        "support_axes": support_axes,
        "answerability": answerability,
        "best_evidence_lane": best_lane,
        "best_pvalue": best_pvalue,
        "evidence_lanes": lanes,
        "supporting_evidence": supporting_evidence,
        "counter_evidence": [],
        "why_not_selected": [],
    }


def _variant_support_axes(best_record: dict[str, Any] | None, best_lane: str | None, score: float) -> dict[str, dict[str, Any]]:
    if not best_record or not best_lane:
        return {
            "trait_specificity": {"support_level": "none", "reason": "No GWAS Catalog trait match observed."},
            "association_strength": {"support_level": "none", "reason": "No matching association p-value observed."},
            "lead_variant_support": {"support_level": "none", "reason": "No matching association observed."},
        }
    return {
        "trait_specificity": {
            "support_level": "high" if best_lane == EXACT_TRAIT_MATCH else "low",
            "reason": "Exact requested trait match." if best_lane == EXACT_TRAIT_MATCH else "Related or nearby trait match; not a direct requested-trait lead.",
            "matched_trait": best_record["phenotype_match"].get("matched_trait"),
        },
        "association_strength": {
            "support_level": _pvalue_support_level(best_record.get("pvalue")),
            "reason": "P-value strength within the GWAS Catalog association record.",
            "pvalue": best_record.get("pvalue"),
        },
        "lead_variant_support": {
            "support_level": "medium" if score > 0 else "none",
            "reason": (
                "This query observes association records for the rsID; it does not independently verify credible-set lead-variant status."
            ),
        },
    }


def _pvalue_support_level(value: Any) -> str:
    numeric = _pvalue_sort_value(value)
    if numeric <= _pvalue_sort_value(HIGH_P.value()):
        return "high"
    if numeric <= _pvalue_sort_value(MEDIUM_P.value()):
        return "medium"
    if numeric < float("inf"):
        return "low"
    return "none"


def _minimum_support_level(values: Iterable[str]) -> str:
    order = {"none": 0, "low": 1, "medium": 2, "high": 3}
    normalized = [str(value or "none") for value in values]
    if not normalized:
        return "none"
    return min(normalized, key=lambda value: order.get(value, 0))


def _candidate_evidence_summary(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": "GWAS Catalog",
        "association_id": record.get("association_id"),
        "study_accession": record["study"].get("accession"),
        "matched_trait": record["phenotype_match"].get("matched_trait"),
        "evidence_lane": record["phenotype_match"].get("evidence_lane"),
        "pvalue": record.get("pvalue"),
        "effect_alleles": record.get("effect_alleles"),
        "mapped_genes": record.get("mapped_genes"),
        "finding": record.get("finding"),
    }


def _lane_weight(lane_name: str | None) -> float:
    if not lane_name:
        return 0.0
    return float(GWAS_VARIANT_PRIORITIZATION.ranking_weights.get(lane_name, 0.0))


def _why_not_selected(candidate: dict[str, Any], selected: dict[str, Any] | None) -> list[str]:
    if not selected:
        return ["No candidate had supported GWAS Catalog phenotype evidence."]
    if candidate["candidate_id"] == selected["candidate_id"]:
        return []
    if candidate["score"] <= 0:
        return ["No meaningful GWAS Catalog trait match was found for the requested phenotype."]
    if candidate["score"] < selected["score"]:
        return [
            f"Evidence lane {candidate['best_evidence_lane']} is weaker than selected lane {selected['best_evidence_lane']}."
        ]
    if _pvalue_sort_value(candidate["best_pvalue"]) > _pvalue_sort_value(selected["best_pvalue"]):
        return ["Same evidence-lane strength as selected candidate, but weaker p-value."]
    return ["Ranked lower by deterministic candidate tie-breaker."]


def _selection_warnings(selected_candidate: dict[str, Any] | None, candidate_matrix: list[dict[str, Any]]) -> list[str]:
    warnings = []
    if any(candidate["answerability"] == "source_unavailable" for candidate in candidate_matrix):
        warnings.append("gwas_catalog_read_failed_for_some_variants:retry_those_variants_before_reading_them_as_unmatched")
    if not selected_candidate:
        return [*warnings, "no_candidate_with_gwas_phenotype_support:review_source_coverage"]
    if selected_candidate["answerability"] != "direct_source_supported":
        warnings.append("selected_candidate_from_adjacent_gwas_trait:keep_lower_support")
    direct_count = sum(1 for candidate in candidate_matrix if candidate["answerability"] == "direct_source_supported")
    if direct_count > 1:
        warnings.append("multiple_candidates_with_direct_gwas_support:inspect_p_values_and_study_contexts")
    return warnings
