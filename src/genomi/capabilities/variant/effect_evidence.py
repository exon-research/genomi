"""Where the effect evidence for a variant lives.

Reading a genotype says which alleles a genome carries, not what they mean.
These next actions name the tool that holds the effect evidence for the variant
that was read, so an answer rests on a source record and not on recall.
"""

from __future__ import annotations

from typing import Any

from ..health_markers.catalog import marker_domains_at

JsonObject = dict[str, Any]


def effect_evidence_actions(
    *, rsid: str | None = None, genome_build: str | None = None, chrom: str | None = None, pos: int | None = None
) -> list[JsonObject]:
    """The curated marker screen for a curated marker, else GWAS associations for an rsID."""

    domains = marker_domains_at(rsid=rsid, genome_build=genome_build, chrom=chrom, pos=pos)
    if domains:
        return [
            {
                "action": "read_curated_marker_effect",
                "operation": "health_markers.scan_markers",
                "params": {"domain_ids": domains},
            }
        ]
    if rsid is None:
        return []
    return [
        {
            "action": "compare_trait_associations",
            "operation": "gwas.compare_variant_associations",
            "params": {"variants": [rsid]},
            "missing_inputs": ["phenotype"],
        }
    ]
