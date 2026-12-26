"""Assess the current genome at the changed alleles using the AGI locus policy."""

from __future__ import annotations

from typing import Any

from ...active_genome_index.reader import ActiveGenomeIndexReader
from ...runtime.parameters.observations import DEPTH, GQ
from .clinvar_changes import CHANGE_KINDS, NO_LONGER_MATCHED


def call_thresholds() -> dict[str, int]:
    return {p.name: p.value() for p in (DEPTH, GQ)}


def attach_current_support(reader: ActiveGenomeIndexReader, comparison: dict[str, Any]) -> None:
    # No current match for a lost record. Never attach today's metrics to a historical call.
    rows = [row for kind in CHANGE_KINDS if kind != NO_LONGER_MATCHED for row in comparison[kind]]
    if not rows:
        return
    thresholds = call_thresholds()
    comparison["current_call_thresholds"] = thresholds
    with reader.locus_genotypes() as panel:
        for row in rows:
            support = panel.resolve_locus_genotype(
                row["chrom"], row["pos"], row["ref"], row["alt"], **thresholds, include_allele_depths=True,
            )
            row["support_status"] = support["support_status"]
            observation = support["sample_observation"]
            if support["support_status"] == "unknown":
                row["site_status"] = observation["site_status"]
            for field in ("depth", "genotype_quality", "filter", "alt_allele_count"):
                if observation.get(field) is not None:
                    row[field] = observation[field]
            if support.get("allele_depths"):
                row["allele_depths"] = support["allele_depths"]
