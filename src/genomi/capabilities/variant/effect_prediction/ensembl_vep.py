"""Variant annotations from the Ensembl Variant Effect Predictor REST service.

Ensembl serves one genome build per host; each host is its own library. One
consequence is requested per alternate allele, chosen by Ensembl's own
transcript ranking (MANE Select, then canonical). Variants more than zero
bases from a transcript are left without a gene, so a gene's scores are never
attached to a variant outside it.
"""

from __future__ import annotations

import json
import urllib.error
from typing import Any

from ....runtime.http_json import fetch_json, post_json
from ....runtime.libraries import manager as library_manager

JsonObject = dict[str, Any]

LIBRARY_BY_GENOME_BUILD = {"GRCh38": "ensembl-vep", "GRCh37": "ensembl-vep-grch37"}
PRIMARY_CHROMOSOMES = frozenset([*(str(number) for number in range(1, 23)), "X", "Y", "MT"])

_VEP_OPTIONS: JsonObject = {
    "AlphaMissense": 1,
    "LoF": 1,
    "canonical": 1,
    "mane": 1,
    "hgvs": 1,
    "variant_class": 1,
    "pick_allele": 1,
    "distance": 0,
}
_TRANSPORT_ERRORS = (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError)


class EnsemblUnavailableError(RuntimeError):
    """The Ensembl REST service did not return a usable response."""

    def __init__(self, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status


def fetch_reference_alleles(
    regions: list[tuple[str, int, int]], *, genome_build: str, timeout: int
) -> dict[tuple[str, int, int], str]:
    """Reference bases for each (chrom, start, end); a region the build does not hold is left out."""

    if not regions:
        return {}
    queries = {f"{chrom}:{start}..{end}:1": (chrom, start, end) for chrom, start, end in regions}
    rows = _post(genome_build, "sequence/region/human", {"regions": list(queries)}, timeout=timeout)
    return {
        queries[str(row.get("query"))]: str(row.get("seq") or "").upper()
        for row in rows
        if isinstance(row, dict) and row.get("query") in queries
    }


def annotate_alleles(vcf_lines: list[str], *, genome_build: str, timeout: int) -> list[JsonObject]:
    if not vcf_lines:
        return []
    return _post(genome_build, "vep/human/region", {"variants": vcf_lines, **_VEP_OPTIONS}, timeout=timeout)


def annotate_rsids(rsids: list[str], *, genome_build: str, timeout: int) -> list[JsonObject]:
    """Annotations for the rsIDs Ensembl holds; an rsID it does not hold has no record."""

    if not rsids:
        return []
    return _post(genome_build, "vep/human/id", {"ids": rsids, **_VEP_OPTIONS}, timeout=timeout)


def fetch_release(genome_build: str, *, timeout: int = 10) -> int | None:
    """The Ensembl release the service annotates with; unknown when the lookup fails."""

    url = f"{_api_base(genome_build)}/info/software?content-type=application/json"
    try:
        release = fetch_json(url, timeout=timeout).get("release")
    except (*_TRANSPORT_ERRORS, AttributeError):
        return None
    return int(release) if isinstance(release, int) else None


def allele_consequences(record: JsonObject) -> list[JsonObject]:
    """One entry per alternate allele of a VEP record, with the consequence Ensembl picked for it."""

    alleles = str(record.get("allele_string") or "").split("/")
    picked = {
        str(consequence.get("variant_allele")): consequence
        for key in ("intergenic_consequences", "transcript_consequences")
        for consequence in record.get(key) or []
        if isinstance(consequence, dict)
    }
    entries: list[JsonObject] = []
    for alt in alleles[1:]:
        consequence = picked.get(alt) or {}
        entries.append(
            {
                "chrom": str(record.get("seq_region_name") or ""),
                "pos": record.get("start"),
                "ref": alleles[0],
                "alt": alt,
                "variant_class": record.get("variant_class"),
                "consequence_terms": list(
                    consequence.get("consequence_terms") or [record.get("most_severe_consequence")]
                ),
                "consequence": consequence,
            }
        )
    return entries


def _api_base(genome_build: str) -> str:
    return library_manager.api_base(LIBRARY_BY_GENOME_BUILD[genome_build])


def _post(genome_build: str, path: str, payload: JsonObject, *, timeout: int) -> list[JsonObject]:
    try:
        rows = post_json(f"{_api_base(genome_build)}/{path}", payload, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise EnsemblUnavailableError(f"HTTP {exc.code}", http_status=exc.code) from exc
    except _TRANSPORT_ERRORS as exc:
        raise EnsemblUnavailableError(str(exc)) from exc
    if not isinstance(rows, list):
        raise EnsemblUnavailableError("unexpected response shape")
    return rows
