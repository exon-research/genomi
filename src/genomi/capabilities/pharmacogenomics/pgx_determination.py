"""What an Active Genome Index can and cannot determine for the hard pharmacogenes.

CYP2D6 phenotype depends on whole-gene deletion, duplication, and CYP2D6/CYP2D7
hybrid alleles, and the HLA risk alleles depend on HLA typing. Neither is
represented in the single-nucleotide and indel records an Active Genome Index
holds, so a review of a drug that depends on one of those genes has to say that
the gene was not determined instead of reporting the gene as an ordinary result.

This module owns the curated catalog and the pure state functions. The sample
side — which marker was observed, which reference population the sample
projects to — is composed in ``review.gene_determination``.
"""

from __future__ import annotations

import json
import re
from importlib import resources as importlib_resources
from typing import Any

JsonObject = dict[str, Any]

DETERMINATION_RESOURCE = ("data", "hard_pharmacogene_determination.json")

VARIANT_ALLELE_OBSERVED = "variant_allele_observed"
REFERENCE_ALLELE_OBSERVED = "reference_allele_observed"
ALLELES_OUTSIDE_DEFINITION = "observed_alleles_outside_definition"
MARKER_NOT_OBSERVED = "not_observed_in_active_genome_index"

POPULATION_VALIDITY_MATCHED = "sample_projects_to_validated_reference_population"
POPULATION_VALIDITY_OUTSIDE = "sample_projects_outside_validated_reference_populations"
POPULATION_VALIDITY_UNKNOWN = "sample_reference_population_context_unavailable"

DATA_RETURNED = "data_returned"
IN_SCOPE_EMPTY = "in_scope_empty"
OUT_OF_SCOPE_FOR_INPUT = "out_of_scope_for_input"

_CATALOG_CACHE: JsonObject | None = None


def determination_catalog() -> JsonObject:
    global _CATALOG_CACHE
    if _CATALOG_CACHE is None:
        resource = importlib_resources.files(__package__).joinpath(*DETERMINATION_RESOURCE)
        payload = json.loads(resource.read_text(encoding="utf-8"))
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("structural_variation_sensitive_genes"), dict)
            or not isinstance(payload.get("hla_alleles"), list)
        ):
            raise RuntimeError("PGx determination data must define gene and HLA allele groups")
        _CATALOG_CACHE = payload
    return _CATALOG_CACHE


def policy_id() -> str:
    return str(determination_catalog()["policy_id"])


def structural_variation_sensitive_genes() -> dict[str, JsonObject]:
    return dict(determination_catalog()["structural_variation_sensitive_genes"])


def hla_allele_records() -> list[JsonObject]:
    return [dict(record) for record in determination_catalog()["hla_alleles"]]


def determination_genes() -> list[str]:
    genes = set(structural_variation_sensitive_genes())
    genes.update(str(record["gene"]).upper() for record in hla_allele_records())
    return sorted(genes)


def hla_records_for_gene(gene: str, *, drug: str | None = None) -> list[JsonObject]:
    """HLA allele records for one gene, narrowed to the drug when it is named.

    A named drug that no record covers returns nothing: an HLA allele is only
    in scope for the drugs its curated context lists.
    """

    gene_symbol = str(gene or "").strip().upper()
    records = [record for record in hla_allele_records() if str(record["gene"]).upper() == gene_symbol]
    drug_name = str(drug or "").strip().casefold()
    if not drug_name:
        return records
    tokens = {token for token in re.split(r"[^a-z0-9]+", drug_name) if token}
    return [
        record
        for record in records
        if any(str(context).casefold() in tokens for context in record.get("drug_contexts") or [])
    ]


def gene_determination_scope(gene: str) -> JsonObject | None:
    """The catalog entry for one gene, as `describe_gene_requirements` reports it."""

    gene_symbol = str(gene or "").strip().upper()
    structural = structural_variation_sensitive_genes().get(gene_symbol)
    hla_records = hla_records_for_gene(gene_symbol)
    if structural is None and not hla_records:
        return None
    scope: JsonObject = {"gene": gene_symbol, "policy_id": policy_id()}
    if structural is not None:
        scope["determination_class"] = structural["determination_class"]
        scope["marker_scope"] = structural["marker_scope"]
        scope["determination_markers"] = structural["determination_markers"]
        scope["not_determinable_allele_classes"] = structural["not_determinable_allele_classes"]
        scope["diplotype_assignment_rule"] = structural["diplotype_assignment_rule"]
        scope["required_evidence"] = structural["required_evidence"]
        scope["next_operations"] = structural["next_operations"]
        scope["sources"] = structural["sources"]
    if hla_records:
        scope["determination_class"] = hla_records[0]["determination_class"]
        scope["hla_alleles"] = [
            {
                "hla_allele": record["hla_allele"],
                "drug_contexts": record["drug_contexts"],
                "proxy_tag": record["proxy_tag"],
                "no_proxy_tag_reason": record.get("no_proxy_tag_reason"),
                "confirmation_required": record["confirmation_required"],
                "sources": record["sources"],
            }
            for record in hla_records
        ]
        scope.setdefault("next_operations", hla_records[0]["next_operations"])
    return scope


def marker_observation_state(
    *,
    reference_allele: str,
    variant_allele: str,
    observed_alleles: list[str],
) -> JsonObject:
    """Classify one marker genotype against its curated alleles.

    Alleles that are neither the curated reference nor the curated variant are
    reported as outside the definition rather than as a reference call: a
    complement-strand genotype must not read as "the risk allele is absent".
    """

    alleles = [str(allele).strip().upper() for allele in observed_alleles if str(allele).strip()]
    if not alleles:
        return {"observation_state": MARKER_NOT_OBSERVED, "variant_allele_count": 0, "observed_alleles": []}
    curated = {reference_allele.upper(), variant_allele.upper()}
    if set(alleles) - curated:
        return {
            "observation_state": ALLELES_OUTSIDE_DEFINITION,
            "variant_allele_count": 0,
            "observed_alleles": alleles,
        }
    count = alleles.count(variant_allele.upper())
    return {
        "observation_state": VARIANT_ALLELE_OBSERVED if count else REFERENCE_ALLELE_OBSERVED,
        "variant_allele_count": count,
        "observed_alleles": alleles,
    }


def population_validity(
    *,
    validated_reference_populations: list[str],
    ancestry_context: JsonObject | None,
) -> JsonObject:
    """Whether the tag's validated populations cover this sample's panel context."""

    validated = [str(code).upper() for code in validated_reference_populations or []]
    context = ancestry_context if isinstance(ancestry_context, dict) else {}
    superpopulation = str(context.get("reference_superpopulation") or "").upper()
    payload: JsonObject = {
        "validated_reference_populations": validated,
        "label_scope": determination_catalog()["reference_population_labels"]["label_source"],
        "sample_reference_population_context": context or {"status": "not_requested"},
    }
    if not superpopulation:
        payload["state"] = POPULATION_VALIDITY_UNKNOWN
        return payload
    payload["state"] = (
        POPULATION_VALIDITY_MATCHED if superpopulation in validated else POPULATION_VALIDITY_OUTSIDE
    )
    return payload
