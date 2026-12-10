"""Gene loss-of-function constraint metrics from the gnomAD GraphQL API.

gnomAD publishes one constraint table per reference genome: genes on GRCh38
carry the v4.1 metrics for the MANE Select transcript, genes on GRCh37 the
v2.1.1 metrics for the canonical transcript. Only Ensembl gene identifiers are
sent.
"""

from __future__ import annotations

import json
import re
import urllib.error
from typing import Any

from ...runtime.http_json import post_json
from ...runtime.libraries import manager as library_manager

JsonObject = dict[str, Any]

LIBRARY = "gnomad"
CONSTRAINT_RELEASE_BY_GENOME_BUILD = {"GRCh38": "gnomAD v4.1 constraint", "GRCh37": "gnomAD v2.1.1 constraint"}
GENES_PER_REQUEST = 25

_GENE_ID_RE = re.compile(r"ENSG[0-9]{11}")
_GENE_FIELDS = (
    "gene_id canonical_transcript_id mane_select_transcript { ensembl_id } "
    "gnomad_constraint { oe_lof oe_lof_upper oe_lof_percentile pLI oe_mis mis_z flags }"
)


class GeneConstraintUnavailableError(RuntimeError):
    """The gnomAD API did not return a usable constraint response."""


def fetch_gene_constraint(gene_ids: list[str], *, genome_build: str, timeout: int = 30) -> dict[str, JsonObject]:
    """Constraint metrics by Ensembl gene id.

    A gene gnomAD does not hold, or holds without constraint metrics, is
    reported as ``in_scope_empty``.
    """

    if genome_build not in CONSTRAINT_RELEASE_BY_GENOME_BUILD:
        raise ValueError(f"gnomAD publishes no gene constraint for genome build {genome_build}")
    wanted = list(dict.fromkeys(gene_id for gene_id in gene_ids if _GENE_ID_RE.fullmatch(gene_id)))
    constraint: dict[str, JsonObject] = {}
    for offset in range(0, len(wanted), GENES_PER_REQUEST):
        batch = wanted[offset : offset + GENES_PER_REQUEST]
        genes = _post_gene_query(batch, genome_build=genome_build, timeout=timeout)
        for index, gene_id in enumerate(batch):
            constraint[gene_id] = _constraint_record(genes.get(f"gene_{index}"))
    return constraint


def _post_gene_query(gene_ids: list[str], *, genome_build: str, timeout: int) -> JsonObject:
    selections = " ".join(
        f'gene_{index}: gene(gene_id: "{gene_id}", reference_genome: {genome_build}) {{ {_GENE_FIELDS} }}'
        for index, gene_id in enumerate(gene_ids)
    )
    try:
        payload = post_json(library_manager.api_base(LIBRARY), {"query": f"{{ {selections} }}"}, timeout=timeout)
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise GeneConstraintUnavailableError(str(exc)) from exc
    genes = payload.get("data") if isinstance(payload, dict) else None
    # A gene gnomAD does not hold comes back as null beside a "Gene not found"
    # error; a reply with no data at all is a failed query.
    if not isinstance(genes, dict):
        raise GeneConstraintUnavailableError("gnomAD returned no gene data")
    return genes


def _constraint_record(gene: object) -> JsonObject:
    metrics = gene.get("gnomad_constraint") if isinstance(gene, dict) else None
    flags = [str(flag) for flag in (metrics or {}).get("flags") or []]
    if not isinstance(metrics, dict) or any(flag.startswith("no_exp") for flag in flags):
        return {"coverage_state": "in_scope_empty"}
    mane_select = gene.get("mane_select_transcript") or {}
    record: JsonObject = {
        "coverage_state": "data_returned",
        "transcript_id": mane_select.get("ensembl_id") or gene.get("canonical_transcript_id"),
        "loeuf": _rounded(metrics.get("oe_lof_upper")),
        "loeuf_percentile": metrics.get("oe_lof_percentile"),
        "pli": _rounded(metrics.get("pLI")),
        "observed_expected_loss_of_function": _rounded(metrics.get("oe_lof")),
        "observed_expected_missense": _rounded(metrics.get("oe_mis")),
        "missense_z": _rounded(metrics.get("mis_z")),
        "flags": flags,
    }
    return {key: value for key, value in record.items() if value not in (None, [])}


def _rounded(value: object) -> float | None:
    return round(float(value), 4) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
