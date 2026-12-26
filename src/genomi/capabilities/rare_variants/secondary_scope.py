"""Which individual ClinVar records can support which secondary screen targets?"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any

from ...evidence.genes import distinct_reported_genes, reported_genes
from ...evidence.store import clinvar_records
from ..health_markers.catalog import marker_records
from . import acmg_secondary_findings as acmg
from . import observed_variants as observed

JsonObject = dict[str, Any]
Allele = observed.Allele
_HFE_C282Y = next(marker for marker in marker_records() if marker["rsid"] == acmg.HFE_C282Y_RSID)
_TRUNCATING = {"nonsense", "stop_gained", "frameshift_variant"}
_ELIGIBLE = "eligible"
_OUTSIDE = "outside_screen"
_DNA = re.compile("[ACGT]+")


def _specified_allele(record: JsonObject) -> bool:
    """Use the build of the ClinVar assertion, even for a lifted sample match."""
    locus = _HFE_C282Y["locus"].get(record["genome_build"])
    if not locus:
        return False
    return observed.clinvar_allele(record) == (
        locus["chrom"], locus["pos"], locus["ref"], _HFE_C282Y["effect_allele"]
    )


def _eligibility(record: JsonObject, gene: str) -> str:
    """A reason other than eligible or outside retains a lead for separate review."""
    rule = acmg.GENES[gene]["reporting_rule"]
    site_specific = rule == acmg.HFE_C282Y_TWO_COPIES
    if site_specific and not _specified_allele(record):
        return _OUTSIDE

    # A symbolic allele cannot be screened by matching the anchor base.
    if (not all(_DNA.fullmatch(record[k]) for k in ("ref", "alt"))
            or record["ref"] == record["alt"] or {"SVTYPE", "CN"} & record["info"].keys()):
        return _OUTSIDE
    label = observed.classification(record)
    if label != observed.PATHOGENIC:
        conflict = label in {observed.CONFLICTING, observed.CONFLICTING_WITH_PATHOGENIC}
        if label == observed.MIXED_PATHOGENIC or (site_specific and conflict):
            return "conflicting_classification"
        return _OUTSIDE

    consequence = None
    if rule == acmg.TRUNCATING_ONE_COPY:
        consequence = observed.consequence(record)
        if not consequence or consequence["class"] != observed.LOSS_OF_FUNCTION:
            return _OUTSIDE

    # Gene identity, not the arbitrary order of symbols or the first colon,
    # determines whether the assertion can be assigned to this screen target.
    genes = distinct_reported_genes(reported_genes(record.get("gene_info")))
    listed_symbols = {g.normalized_symbol for g in genes if g.normalized_symbol in acmg.GENES}
    if gene not in listed_symbols:
        return _OUTSIDE
    if len({g.identity for g in genes}) != 1 or len(listed_symbols) != 1:
        return "unresolved_multiple_clinvar_genes"
    if consequence and not _TRUNCATING.intersection(consequence["terms"]):
        return "truncation_not_established"
    return _ELIGIBLE


@dataclass
class ScreenInventory:
    listed: dict[str, set[Allele]] = field(default_factory=dict)
    withheld: dict[str, dict[Allele, set[str]]] = field(default_factory=dict)


def inventory(evidence_db: Path, build: str) -> ScreenInventory:
    """Index the installed release without consulting any sample genotypes."""
    selected = ScreenInventory()
    specific = [g for g, d in acmg.GENES.items() if d["reporting_rule"] == acmg.HFE_C282Y_TWO_COPIES]
    # Site-specific criteria need the conflicting record even when the label
    # itself contains no mention of pathogenicity.
    for genes, labels_only in (([g for g in acmg.GENES if g not in specific], True), (specific, False)):
        for record in clinvar_records.iter_clinvar_records_for_genes(
            evidence_db, genes, genome_build=build, pathogenic_labelled_only=labels_only,
        ):
            gene = record["gene"]
            scope = _eligibility(record, gene)
            if scope == _OUTSIDE:
                continue
            allele = observed.clinvar_allele(record)
            if scope == _ELIGIBLE:
                selected.listed.setdefault(gene, set()).add(allele)
            else:
                selected.withheld.setdefault(gene, {}).setdefault(allele, set()).add(scope)
    # An independently qualifying assertion on the same gene and allele counts
    # once. The unresolved assertion cannot lend it review strength.
    for gene, alleles in selected.withheld.items():
        for allele in selected.listed.get(gene, ()):
            alleles.pop(allele, None)
    return selected


def partition_matches(matches_path: Path) -> tuple[
    str | None, dict[tuple[str, Allele], JsonObject], dict[tuple[str, Allele, str], JsonObject]
]:
    build = None
    eligible: dict[tuple[str, Allele], JsonObject] = {}
    withheld: dict[tuple[str, Allele, str], JsonObject] = {}
    for match in clinvar_records.iter_clinvar_matches(matches_path):
        record = match["clinvar"]
        build = build or record["genome_build"]
        for gene in sorted({g.normalized_symbol for g in reported_genes(record.get("gene_info"))} & acmg.GENES.keys()):
            scope = _eligibility(record, gene)
            if scope == _OUTSIDE:
                continue
            allele = observed.clinvar_allele(record)
            if scope == _ELIGIBLE:
                key = (gene, allele)
                eligible[key] = observed.preferred_match(eligible.get(key), match)
            else:
                # Collapse repeated observations, never distinct source assertions.
                # ClinVar IDs can be absent, repeated or shared by several records.
                source_key = (gene, allele, json.dumps(record, sort_keys=True))
                withheld[source_key] = observed.preferred_match(withheld.get(source_key), match)
    return build, eligible, withheld


def pending_record(match: JsonObject, gene: str, genotype: JsonObject) -> JsonObject:
    """Describe a matched record without asserting a gene, phenotype or copy-rule fit."""
    record = match["clinvar"]
    row = {
        "screen_gene": gene,
        "reason": _eligibility(record, gene),
        "reported_genes": [g.evidence() for g in reported_genes(record.get("gene_info"))],
        "variant": observed.variant_identity(match),
        "genotype": genotype,
        "clinvar": observed.clinvar_evidence(record),
    }
    if consequence := observed.consequence(record):
        row["record_consequence"] = consequence
    return row
