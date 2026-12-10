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
    *,
    rsid: str | None = None,
    genome_build: str | None = None,
    chrom: str | None = None,
    pos: int | None = None,
    ref: str | None = None,
    alt: str | None = None,
    clinvar_record_found: bool | None = None,
) -> list[JsonObject]:
    """The curated marker screen for a curated marker; otherwise GWAS
    associations for an rsID, and computational predictions for a variant
    ClinVar was consulted for and holds no record of.

    ``clinvar_record_found`` is None when the caller did not consult ClinVar.
    """

    domains = marker_domains_at(rsid=rsid, genome_build=genome_build, chrom=chrom, pos=pos)
    if domains:
        return [
            {
                "action": "read_curated_marker_effect",
                "operation": "health_markers.scan_markers",
                "params": {"domain_ids": domains},
            }
        ]
    actions: list[JsonObject] = []
    if rsid is not None:
        actions.append(
            {
                "action": "compare_trait_associations",
                "operation": "gwas.compare_variant_associations",
                "params": {"variants": [rsid]},
                "missing_inputs": ["phenotype"],
            }
        )
    variant = _prediction_variant(rsid=rsid, chrom=chrom, pos=pos, ref=ref, alt=alt)
    if variant is not None and clinvar_record_found is False:
        params: JsonObject = {"variants": [variant]}
        if genome_build is not None:
            params["genome_build"] = genome_build
        actions.append(
            {
                "action": "fetch_computational_effect_predictions",
                "operation": "variant.fetch_effect_predictions",
                "params": params,
            }
        )
    return actions


def _prediction_variant(
    *, rsid: str | None, chrom: str | None, pos: int | None, ref: str | None, alt: str | None
) -> JsonObject | None:
    """The exact allele when it is known, else the rsID; a bare position names no allele to score."""

    if None not in (chrom, pos, ref, alt):
        return {"chrom": chrom, "pos": pos, "ref": ref, "alt": alt}
    if rsid is not None:
        return {"rsid": rsid}
    return None
