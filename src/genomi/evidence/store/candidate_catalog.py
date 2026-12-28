"""Group all ClinVar matches before selecting alleles and projecting evidence."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...coordinates import chromosome_key
from .allele_evidence import Allele
from .candidate_calls import resolve_sample_calls
from .candidate_records import _ordered_candidate_evidence_groups, source_records
from .clinvar_match_provenance import (
    MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE,
    MATCH_BASIS_EXACT_ALLELE,
    MATCH_BASIS_LIFTOVER_EXACT_ALLELE,
    candidate_allele_from_match,
)
from .clinvar_records import iter_clinvar_matches
from .helpers import _ordered_unique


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
    multiple_samples: bool = False


def matched_alleles(path: Path) -> Iterator[tuple[Allele, dict[str, Any]]]:
    grouped: dict[Allele, dict[str, Any]] = {}
    # Determine scope before grouping or filtering. Different samples can
    # contribute disjoint alleles, even to the same gene and condition.
    # A combined single-person index can retain different source labels for
    # the same sample column. The column index identifies the sample.
    sample_indices = set()
    for item in iter_clinvar_matches(path):
        sample = item.get("sample_variant") or {}
        sample_indices.add(sample.get("sample_index"))
        allele = candidate_allele_from_match(item, sample)
        key = (chromosome_key(str(allele["chrom"])), int(allele["pos"] or 0), str(allele["ref"]), str(allele["alt"]))
        if key not in grouped:
            grouped[key] = {"candidate_allele": allele, "records": []}
        elif grouped[key]["candidate_allele"]["chrom"] != allele["chrom"]:
            # One candidate per allele even when release rows use different aliases.
            # The original contig stays on every source row.
            grouped[key]["candidate_allele"]["chrom"] = key[0]
        grouped[key]["records"].append(item)

    for key in sorted(grouped):
        group = grouped.pop(key)
        if len(group["records"]) > 1:
            # Reproducible source and match-basis ties across VCF and AGI
            # traversal orders, even for distinct records without IDs.
            group["records"].sort(key=lambda item: json.dumps(item, sort_keys=True))
        # Preserve a single spelling in downstream frequency queries and reports.
        annotation = _build_clinvar_annotation(group, multiple_samples=len(sample_indices) > 1)
        yield (str(group["candidate_allele"]["chrom"]), *key[1:]), annotation


def _build_clinvar_annotation(group: dict[str, Any], *, multiple_samples: bool) -> dict[str, Any]:
    """Project source-linked records once for both static and scored inventories."""
    candidate_allele = group["candidate_allele"]
    records = group["records"]
    sample, match_provenance = resolve_sample_calls(records, multiple_samples=multiple_samples)
    clinvar_records = source_records(records)
    clinical_significance = Counter(record.get("clinical_significance") or "missing" for record in clinvar_records)
    review_status: Counter[str] = Counter(record.get("review_status") or "missing" for record in clinvar_records)
    genes = sorted({gene for record in clinvar_records for gene in record["genes"]})
    conditions = _ordered_unique(record.get("conditions") for record in clinvar_records if record.get("conditions"))
    clinvar_ids = _ordered_unique(record.get("clinvar_id") for record in clinvar_records if record.get("clinvar_id"))
    return {
        "candidate_allele": candidate_allele,
        "variant": {
            "chrom": sample.get("chrom"),
            "pos": sample.get("pos"),
            "ref": sample.get("ref"),
            "alt": sample.get("alt"),
            "id": sample.get("id"),
            "filter": sample.get("filter"),
            "genotype_filter": sample.get("genotype_filter"),
            "genotype": sample.get("genotype"),
            "depth": sample.get("depth"),
            "genotype_quality": sample.get("genotype_quality"),
            "record_kind": sample.get("record_kind"),
            "observed_alleles": sample.get("observed_alleles"),
            "source_record_ref": sample.get("source_record_ref"),
            "source_record_alt": sample.get("source_record_alt"),
            "source_record_format": sample.get("source_record_format"),
            "source_record_record_kind": sample.get("source_record_record_kind"),
            "source_record_observed_alleles": sample.get("source_record_observed_alleles"),
            "source_record_info": sample.get("source_record_info"),
            "agi_record_ref": sample.get("agi_record_ref"),
            "agi_record_alt": sample.get("agi_record_alt"),
            "agi_record_format": sample.get("agi_record_format"),
            "agi_record_record_kind": sample.get("agi_record_record_kind"),
            "agi_record_observed_alleles": sample.get("agi_record_observed_alleles"),
            "agi_record_info": sample.get("agi_record_info"),
        },
        "genes": genes,
        "clinvar": {
            "match_records": len(records),
            "records": clinvar_records,
            "clinical_significance_counts": clinical_significance.most_common(),
            "review_status_counts": review_status.most_common(),
            "clinvar_ids": clinvar_ids,
            "conditions": conditions,
            "match_basis_counts": match_provenance["match_basis_counts"],
            "source_format_counts": match_provenance["source_format_counts"],
            "source_record_format_counts": match_provenance["source_record_format_counts"],
            "agi_record_format_counts": match_provenance["agi_record_format_counts"],
        },
        "match_provenance": match_provenance,
        "evidence_groups": _ordered_candidate_evidence_groups([
            name for record in clinvar_records for name in record["evidence_groups"]
        ]),
    }


def select_matches(path: Path, evidence_groups: list[str]) -> CandidateCatalog:
    wanted = set(evidence_groups)
    catalog = CandidateCatalog()
    for key, group in matched_alleles(path):
        clinvar = group["clinvar"]
        catalog.multiple_samples |= group["match_provenance"].get("sample_call_state") == "multiple_samples"
        bases = dict(group["match_provenance"]["match_basis_counts"])
        catalog.variants += 1
        catalog.exact += MATCH_BASIS_EXACT_ALLELE in bases or MATCH_BASIS_LIFTOVER_EXACT_ALLELE in bases
        catalog.inferred += MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE in bases
        catalog.provenance.update(bases)
        catalog.significance.update(dict(clinvar["clinical_significance_counts"]))
        catalog.review.update(dict(clinvar["review_status_counts"]))
        catalog.available.update(group["evidence_groups"])
        if not wanted.isdisjoint(group["evidence_groups"]):
            catalog.selected[key] = group
    return catalog
