"""Group all ClinVar matches before selecting alleles and projecting evidence."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .allele_evidence import Allele
from .candidate_scoring import _candidate_evidence_groups
from .clinvar_match_provenance import (
    MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE,
    MATCH_BASIS_EXACT_ALLELE,
    MATCH_BASIS_LIFTOVER_EXACT_ALLELE,
    candidate_allele_from_match,
    match_basis_from_record,
)
from .helpers import _iter_jsonl


@dataclass
class CandidateCatalog:
    selected: dict[Allele, dict[str, Any]] = field(default_factory=dict)
    available: Counter[str] = field(default_factory=Counter)
    significance: Counter[str] = field(default_factory=Counter)
    review: Counter[str] = field(default_factory=Counter)
    provenance: Counter[str] = field(default_factory=Counter)
    variants: int = 0
    exact: int = 0
    inferred: int = 0


def select_matches(path: Path, evidence_groups: list[str]) -> CandidateCatalog:
    grouped: dict[Allele, dict[str, Any]] = {}
    for item in _iter_jsonl(path):
        sample = item.get("sample_variant") or {}
        allele = candidate_allele_from_match(item, sample)
        key = (str(allele["chrom"]), int(allele["pos"] or 0), str(allele["ref"]), str(allele["alt"]))
        if key not in grouped:
            grouped[key] = {"candidate_allele": allele, "sample_variant": sample, "records": []}
        grouped[key]["records"].append(item)

    wanted = set(evidence_groups)
    catalog = CandidateCatalog(variants=len(grouped))
    for key, group in grouped.items():
        significance: Counter[str] = Counter()
        exact = inferred = False
        for item in group["records"]:
            clinvar = item.get("clinvar") or {}
            significance[clinvar.get("clinical_significance") or "missing"] += 1
            catalog.review[clinvar.get("review_status") or "missing"] += 1
            basis = match_basis_from_record(item)
            catalog.provenance[basis] += 1
            exact |= basis in (MATCH_BASIS_EXACT_ALLELE, MATCH_BASIS_LIFTOVER_EXACT_ALLELE)
            inferred |= basis == MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE
        catalog.exact += exact
        catalog.inferred += inferred
        catalog.significance.update(significance)
        groups = _candidate_evidence_groups(significance)
        catalog.available.update(groups)
        if not wanted.isdisjoint(groups):
            group["clinical_significance"] = significance
            group["evidence_groups"] = groups
            catalog.selected[key] = group
    return catalog
