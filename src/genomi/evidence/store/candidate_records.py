"""ClinVar source facts and classification rules, separate from sample calls."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .clinvar_match_provenance import match_basis_from_record
from .constants import (
    ASSOCIATION_CLINSIG,
    BENIGN_CLINSIG,
    CANDIDATE_EVIDENCE_GROUPS,
    CONFLICTING_CLINSIG,
    DRUG_RESPONSE_CLINSIG,
    HIGH_REVIEW_STATUS,
    LOW_PENETRANCE_CLINSIG,
    LOW_REVIEW_STATUS,
    VUS_CLINSIG,
)
from .helpers import _clinical_significance_components, _gene_symbols, _has_strict_pathogenic_component

Record = dict[str, Any]
_RECORD_FIELDS = (
    "clinvar_id", "allele_id", "chrom", "pos", "ref", "alt", "genome_build",
    "clinical_significance", "review_status",
    "gene_info", "conditions", "condition_identifiers", "hgvs", "source_version",
)
_CLASSIFICATION_TAGS = {
    "clinvar_conflicting": "clinvar_conflicting",
    "clinvar_vus": "clinvar_vus",
    "clinvar_risk_association_protective": "clinvar_association_or_risk",
    "clinvar_drug_response": "clinvar_drug_response",
    "clinvar_benign": "clinvar_benign_or_likely_benign",
}
_CLASSIFICATION_SCORES = {
    "clinvar_p_lp": 100,
    "clinvar_conflicting": 75,
    "clinvar_vus": 55,
    "clinvar_risk_association_protective": 35,
    "clinvar_drug_response": 35,
    "clinvar_benign": 10,
}


def source_records(matches: list[Record]) -> list[Record]:
    """Link each source assertion to its own review, genes, condition and matches."""
    by_record: dict[tuple[Any, ...], Counter[str]] = {}
    for match in matches:
        clinvar = match.get("clinvar") or {}
        key = tuple(clinvar.get(field) for field in _RECORD_FIELDS)
        by_record.setdefault(key, Counter())[match_basis_from_record(match)] += 1
    records = []
    for key, basis in by_record.items():
        record = dict(zip(_RECORD_FIELDS, key, strict=True))
        record["genes"] = sorted(_gene_symbols(record.pop("gene_info") or ""))
        record["match_basis_counts"] = [[name, count] for name, count in basis.most_common()]
        record["evidence_groups"] = _candidate_evidence_groups(Counter([record["clinical_significance"] or "missing"]))
        records.append(record)
    return records


def review_state(status: str | None) -> str:
    if status in HIGH_REVIEW_STATUS:
        return "high"
    if status in LOW_REVIEW_STATUS:
        return "low"
    if status and _canonical_review(status) == "criteria_provided,_conflicting_classifications":
        return "conflicting"
    return "missing"


def _canonical_review(status: str) -> str:
    return status.replace("conflicting_interpretations", "conflicting_classifications")


def _candidate_tags(records: list[Record]) -> list[str]:
    groups = {group for record in records for group in record["evidence_groups"]}
    selected = [_CLASSIFICATION_TAGS[group] for group in groups if group != "clinvar_p_lp"]
    if _has_strict_pathogenic_component(Counter(r["clinical_significance"] or "" for r in records)):
        selected.append("clinvar_strict_p_lp")
    if any(low_penetrance(record) for record in records):
        selected.append("clinvar_low_penetrance")
    # A high review of a lower-ranked classification cannot strengthen the
    # classification responsible for this candidate's rank.
    leading = max(_classification_score(record) for record in records)
    reviews = {review_state(record["review_status"]) for record in records if _classification_score(record) == leading}
    if "high" in reviews:
        selected.append("higher_review_status")
    if "low" in reviews:
        selected.append("low_review_status")
    if any(review_state(record["review_status"]) == "conflicting" for record in records):
        selected.append("review_status_conflicting")
    return sorted(selected)


def low_penetrance(record: Record) -> bool:
    return _has_low_penetrance_component(_clinical_significance_components(Counter([record["clinical_significance"] or ""])))


def _classification_score(record: Record) -> int:
    return max((_CLASSIFICATION_SCORES[group] for group in record["evidence_groups"]), default=0)


def _clinvar_triage_score(records: list[Record]) -> int:
    return max(
        _classification_score(record) + _review_status_score(record["review_status"] or "missing")
        for record in records
    )


def _candidate_evidence_groups(clinical_significance: Counter[str]) -> list[str]:
    components = _clinical_significance_components(clinical_significance)
    groups: list[str] = []
    if _has_strict_pathogenic_component(clinical_significance) or _has_low_penetrance_component(components):
        groups.append("clinvar_p_lp")
    if CONFLICTING_CLINSIG in components:
        groups.append("clinvar_conflicting")
    if VUS_CLINSIG in components:
        groups.append("clinvar_vus")
    if components & ASSOCIATION_CLINSIG:
        groups.append("clinvar_risk_association_protective")
    if components & DRUG_RESPONSE_CLINSIG:
        groups.append("clinvar_drug_response")
    if components & BENIGN_CLINSIG:
        groups.append("clinvar_benign")
    return _ordered_candidate_evidence_groups(groups)


def _has_low_penetrance_component(components: set[str]) -> bool:
    return bool(components & LOW_PENETRANCE_CLINSIG)


def _review_status_score(status: str) -> int:
    return {
        "practice_guideline": 12,
        "reviewed_by_expert_panel": 10,
        "criteria_provided,_multiple_submitters,_no_conflicts": 8,
        "criteria_provided,_single_submitter": 3,
        "criteria_provided,_conflicting_classifications": 2,
        "no_assertion_criteria_provided": 0,
    }.get(_canonical_review(status), 1)


def _ordered_candidate_evidence_groups(groups: list[str]) -> list[str]:
    order = {group: index for index, (group, _description) in enumerate(CANDIDATE_EVIDENCE_GROUPS)}
    return sorted(set(groups), key=lambda group: (order.get(group, len(order)), group))
