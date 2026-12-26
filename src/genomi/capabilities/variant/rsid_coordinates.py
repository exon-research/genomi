"""Reference coordinates for an rsID from the Ensembl Variation REST API.

A callset that carries no rsID labels can only be queried by position, so an
rsID question needs the variant's coordinates in the callset's genome build
first. Ensembl serves one build per host; each host is its own library.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ...coordinates import is_rsid as is_rsid
from ...evidence import envelope as _env
from ...runtime.http_json import fetch_json_with_trace
from ...runtime.libraries import manager as library_manager
from .effect_evidence import effect_evidence_actions

JsonObject = dict[str, Any]

FETCH_RSID_COORDINATES_OPERATION = "variant.fetch_rsid_coordinates"
LIBRARY_BY_GENOME_BUILD = {"GRCh38": "ensembl-variation", "GRCh37": "ensembl-variation-grch37"}

_PRIMARY_CHROMOSOMES = frozenset([*(str(number) for number in range(1, 23)), "X", "Y", "MT"])
_BASES = frozenset("ACGT")
_NOT_FOUND = object()


def fetch_rsid_coordinates(
    rsid: str,
    *,
    genome_build: str,
    timeout: int = 20,
    urlopen: Callable[..., Any] | None = None,
) -> JsonObject:
    library = LIBRARY_BY_GENOME_BUILD[genome_build]
    raw_calls: list[JsonObject] = []
    record = fetch_json_with_trace(
        library_manager.api_base(library),
        f"variation/human/{rsid}",
        raw_calls=raw_calls,
        timeout=timeout,
        not_found_payload=_NOT_FOUND,
        urlopen=urlopen,
    )
    http_status = raw_calls[-1].get("status")
    result: JsonObject = {"rsid": rsid, "genome_build": genome_build, "source": library}
    query_scope = {"rsid": rsid, "genome_build": genome_build}
    coverage = {"consulted_sources": [library]}
    # Ensembl answers an rsID it does not hold with HTTP 400.
    not_held = record is _NOT_FOUND or (record is None and http_status == 400)
    if record is None and not not_held:
        result["status"] = "source_unavailable"
        result["evidence_envelope"] = _env.not_assessed(
            operation=FETCH_RSID_COORDINATES_OPERATION,
            reason="the Ensembl Variation API did not return a usable response",
            query_scope=query_scope,
            coverage=coverage,
            observations={"status": "source_unavailable", "http_status": http_status},
            guidance=["source_unavailable:retry_or_use_alternate_source"],
            next_actions=[{"action": "retry_or_use_alternate_source"}],
        )
        return result

    coordinates = [] if not_held else _primary_assembly_coordinates(record, genome_build)
    result["status"] = "completed"
    result["coverage_state"] = "data_returned" if coordinates else "in_scope_empty"
    result["coordinates"] = coordinates
    if not coordinates:
        result["evidence_envelope"] = _env.empty_consulted_scope(
            operation=FETCH_RSID_COORDINATES_OPERATION,
            query_scope=query_scope,
            coverage=coverage,
            observations={"coordinate_count": 0},
            requires_for_true_negative=[_env.REQ_SCOPE_ALIGNMENT],
            guidance=["rsid_coordinates_not_found:confirm_rsid_or_supply_chrom_and_pos"],
        )
        return result

    current_rsid = str(record.get("name") or rsid)
    if current_rsid != rsid:
        result["current_rsid"] = current_rsid
    result["evidence_envelope"] = _env.evidence_present(
        operation=FETCH_RSID_COORDINATES_OPERATION,
        query_scope=query_scope,
        coverage=coverage,
        observations={"coordinate_count": len(coordinates)},
        answer_readiness=_env.SCOPED_ANSWER_ONLY,
        guidance=["rsid_coordinates_resolved:use_the_same_build_for_coordinate_lookups"],
        next_actions=[
            *(_coordinate_action(coordinate, genome_build) for coordinate in coordinates),
            *effect_evidence_actions(rsid=current_rsid),
        ],
    )
    return result


def _primary_assembly_coordinates(record: JsonObject, genome_build: str) -> list[JsonObject]:
    variant_class = record.get("var_class")
    coordinates: list[JsonObject] = []
    for mapping in record.get("mappings") or []:
        chrom = str(mapping.get("seq_region_name") or "")
        if mapping.get("assembly_name") != genome_build or chrom not in _PRIMARY_CHROMOSOMES:
            continue
        coordinate: JsonObject = {
            "chrom": chrom,
            "start": int(mapping["start"]),
            "end": int(mapping["end"]),
            "strand": int(mapping.get("strand") or 1),
            "alleles": str(mapping.get("allele_string") or "").split("/"),
        }
        if variant_class:
            coordinate["variant_class"] = variant_class
        coordinates.append(coordinate)
    return coordinates


def _coordinate_action(coordinate: JsonObject, genome_build: str) -> JsonObject:
    """Resolve this placement publicly unless the caller adds an approved agi_id.

    One read by position returns whichever allele the genome carries there, so
    a site with several alternate alleles needs one call, not one per allele.
    Variants spanning more than one base are written differently by Ensembl and
    by VCF, so they are read as a region.
    """

    start, end = sorted((coordinate["start"], coordinate["end"]))
    if start == end and all(allele in _BASES for allele in coordinate["alleles"]):
        params: JsonObject = {"chrom": coordinate["chrom"], "pos": start}
    else:
        params = {"region": f"{coordinate['chrom']}:{start}-{end}"}
    return {
        "action": "resolve_public_coordinate",
        "operation": "variant.resolve",
        "params": {**params, "genome_build": genome_build, "include_active_genome_index": False},
    }
