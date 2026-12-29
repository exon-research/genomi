"""Gene loss-of-function constraint metrics from the gnomAD GraphQL API.

gnomAD publishes one constraint table per reference genome: genes on GRCh38
carry the v4.1 metrics for the MANE Select transcript, genes on GRCh37 the
v2.1.1 metrics for the canonical transcript. Only Ensembl gene identifiers are
sent.
"""

from __future__ import annotations

import http.client
import json
import re
import sys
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
# Ratios may exceed one, and the signed Z score can be negative.
_METRIC_BOUNDS = {
    "oe_lof_upper": (0, sys.float_info.max),
    "oe_lof": (0, sys.float_info.max),
    "oe_mis": (0, sys.float_info.max),
    "oe_lof_percentile": (0, 100),
    "pLI": (0, 1),
    "mis_z": (-sys.float_info.max, sys.float_info.max),
}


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
    failure = None
    for offset in range(0, len(wanted), GENES_PER_REQUEST):
        batch = wanted[offset : offset + GENES_PER_REQUEST]
        try:
            genes, failed = _post_gene_query(batch, genome_build=genome_build, timeout=timeout)
        except GeneConstraintUnavailableError as exc:
            failure = exc
            continue
        for index, gene_id in enumerate(batch):
            alias = f"gene_{index}"
            if alias in genes and alias not in failed:
                constraint[gene_id] = _constraint_record(genes[alias], gene_id)
    if failure is not None and not constraint:
        raise failure
    return {gene_id: constraint.get(gene_id, {"coverage_state": "source_unavailable"}) for gene_id in wanted}


def _post_gene_query(gene_ids: list[str], *, genome_build: str, timeout: int) -> tuple[JsonObject, set[str]]:
    selections = " ".join(
        f'gene_{index}: gene(gene_id: "{gene_id}", reference_genome: {genome_build}) {{ {_GENE_FIELDS} }}'
        for index, gene_id in enumerate(gene_ids)
    )
    try:
        payload = post_json(library_manager.api_base(LIBRARY), {"query": f"{{ {selections} }}"}, timeout=timeout)
    except (OSError, http.client.HTTPException, json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise GeneConstraintUnavailableError(str(exc)) from exc
    genes = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(genes, dict):
        raise GeneConstraintUnavailableError("gnomAD returned no gene data")
    aliases = {f"gene_{index}" for index in range(len(gene_ids))}
    failed: set[str] = set()
    errors = payload.get("errors", [])
    if not isinstance(errors, list) or payload.get("error") or genes.get("error") or genes.get("errors"):
        return genes, aliases
    for error in errors:
        path = error.get("path") if isinstance(error, dict) else None
        if not isinstance(path, list) or not path or not isinstance(path[0], str) or path[0] not in aliases:
            return genes, aliases
        alias = path[0]
        if len(path) == 1 and genes.get(alias) is None and error.get("message") == "Gene not found":
            continue
        failed.add(alias)
    return genes, failed


def _valid_metrics(metrics: JsonObject) -> bool:
    present = False
    for key, (low, high) in _METRIC_BOUNDS.items():
        value = metrics.get(key)
        if value is None:
            continue
        if type(value) not in (float, int) or not low <= value <= high:
            return False
        present = True
    return present


def _constraint_record(gene: object, gene_id: str) -> JsonObject:
    unavailable = {"coverage_state": "source_unavailable"}
    empty = {"coverage_state": "in_scope_empty"}
    if gene is None:
        return empty
    if not isinstance(gene, dict) or gene.get("error") or gene.get("errors"):
        return unavailable
    if gene.get("gene_id") != gene_id or "gnomad_constraint" not in gene:
        return unavailable
    metrics = gene["gnomad_constraint"]
    if metrics is None:
        return empty
    if not isinstance(metrics, dict) or metrics.get("error") or metrics.get("errors"):
        return unavailable
    flags = metrics.get("flags")
    if flags is None:
        flags = []
    if not isinstance(flags, list) or any(not isinstance(flag, str) for flag in flags):
        return unavailable
    if any(flag.startswith("no_exp") for flag in flags):
        return empty
    if not _valid_metrics(metrics):
        return unavailable
    mane_select = gene.get("mane_select_transcript")
    if mane_select is None:
        mane_select = {}
    if not isinstance(mane_select, dict) or mane_select.get("error") or mane_select.get("errors"):
        return unavailable
    transcript = mane_select.get("ensembl_id") or gene.get("canonical_transcript_id")
    if transcript is not None and not isinstance(transcript, str):
        return unavailable
    record: JsonObject = {
        "coverage_state": "data_returned",
        "transcript_id": transcript,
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
