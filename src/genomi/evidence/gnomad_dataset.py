"""Bind gnomAD variant identifiers, which do not contain an assembly, to the correct dataset."""

from __future__ import annotations

import math
import re
from typing import Any

from ..runtime.liftover import normalize_build

# https://github.com/broadinstitute/gnomad-browser/discussions/1061
# https://gnomad.broadinstitute.org/news/2023-11-gnomad-v4-0/
DEFAULT_DATASETS = {"GRCh37": "gnomad_r2_1", "GRCh38": "gnomad_r4"}
DATASET_BUILDS = {"gnomad_r2_1": "GRCh37", "gnomad_r3": "GRCh38", "gnomad_r4": "GRCh38"}


def population_dataset(build: str, requested: str | None = None) -> str:
    assembly = normalize_build(build)
    if requested is None:
        return DEFAULT_DATASETS[assembly]
    if not isinstance(requested, str) or not re.fullmatch(r"[_A-Za-z][_A-Za-z0-9]*", requested):
        raise ValueError("Provide a gnomAD dataset identifier.")
    for dataset, supported in DATASET_BUILDS.items():
        if requested.lower() == dataset or requested.lower().startswith(dataset + "_"):
            if requested.lower() != requested:
                raise ValueError("gnomAD dataset identifiers are case sensitive.")
            if supported != assembly:
                raise ValueError(f"Dataset {requested} requires {supported} coordinates.")
            break
    return requested


def compatible_frequency_sql(build: str) -> str:
    """Ignore legacy API rows fetched for a different assembly, before ranking or LIMIT.

    Only constants from the registry above enter SQL. File imports and custom
    sources may carry similar names, so check the stored provenance first.
    """
    try:
        assembly = normalize_build(build)
    except ValueError:
        return "1"  # Other assemblies can have caller-supplied file imports.
    incompatible = [
        f"(source_version = '{name}' or source_version glob '{name}_*')"
        for name, supported in DATASET_BUILDS.items() if supported != assembly
    ]
    return f"""case
        when not json_valid(raw_info_json) then 1
        when json_extract(raw_info_json, '$.api') is not 'gnomad_browser_graphql' then 1
        else not ({" or ".join(incompatible)}) end"""


def canonical_allele(chrom: str, pos: int, ref: str, alt: str) -> tuple[str, int, str, str]:
    """Normalize spelling only. Do not shift coordinates or guess another assembly."""
    if not isinstance(chrom, str) or not isinstance(ref, str) or not isinstance(alt, str):
        raise ValueError("Provide a chromosome and reference and alternate bases.")
    chrom = chrom.removeprefix("chr")
    if not chrom or "-" in chrom or type(pos) is not int or pos < 1:
        raise ValueError("Provide a chromosome and positive one-based position.")
    ref, alt = ref.upper(), alt.upper()
    if ref == alt or not all(re.fullmatch("[ACGT]+", allele) for allele in (ref, alt)):
        raise ValueError("Provide distinct reference and alternate DNA alleles.")
    return chrom, pos, ref, alt


def checked_variant(response: object, expected: tuple[str, int, str, str]) -> dict[str, Any] | None:
    """Only explicit GraphQL null establishes that the query returned no allele."""
    if isinstance(response, dict) and response.get("errors"):
        raise RuntimeError("gnomAD API returned errors for this query.")
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict) or "variant" not in data:
        raise RuntimeError("gnomAD API omitted the requested variant field.")
    variant = data["variant"]
    if variant is None:
        return None
    if not isinstance(variant, dict):
        raise RuntimeError("gnomAD API returned an invalid variant.")
    try:
        observed = canonical_allele(variant.get("chrom"), variant.get("pos"), variant.get("ref"), variant.get("alt"))
    except ValueError as exc:
        raise RuntimeError("gnomAD API returned incomplete allele coordinates.") from exc
    chrom, pos, ref, alt = expected
    variant_id = f"{chrom}-{pos}-{ref}-{alt}"
    if observed != expected or str(variant.get("variant_id", variant_id)).removeprefix("chr").upper() != variant_id.upper():
        raise RuntimeError("gnomAD API returned a different allele.")
    if all(variant.get(kind) is None for kind in ("exome", "genome")):
        raise RuntimeError("gnomAD API returned no frequency data for this variant.")
    for kind in ("exome", "genome"):
        group = variant.get(kind)
        if group is None:
            continue
        _check_frequency(group)
        populations = group.get("populations")
        if populations is None:
            continue
        if not isinstance(populations, list):
            raise RuntimeError("gnomAD API returned an invalid population list.")
        seen = {"global"}
        for population in populations:
            _check_frequency(population)
            name = population.get("id")
            if not isinstance(name, str) or not name.strip() or name in seen:
                raise RuntimeError("gnomAD API returned a missing or duplicate population ID.")
            seen.add(name)
    return {**variant, "chrom": chrom, "pos": pos, "ref": ref, "alt": alt, "variant_id": variant_id}


def _check_frequency(record: object) -> None:
    if not isinstance(record, dict) or not {"ac", "an"} <= record.keys():
        raise RuntimeError("gnomAD API omitted allele counts.")
    counts = [record.get(field) for field in ("ac", "an", "homozygote_count")]
    if any(value is not None and (type(value) is not int or value < 0) for value in counts):
        raise RuntimeError("gnomAD API returned an invalid count.")
    ac, an, _ = counts
    if ac is not None and an is not None and ac > an:
        raise RuntimeError("gnomAD API allele count exceeds the number of alleles.")
    af = record.get("af")
    if af is not None and (type(af) not in (int, float) or not math.isfinite(af) or not 0 <= af <= 1):
        raise RuntimeError("gnomAD API returned an invalid frequency.")


def population_lookup(locus: dict[str, Any], *, source: str | None = None) -> dict[str, Any] | None:
    """Offer just the public parameters accepted by the frequency lookup.

    A filtered request for a local panel cannot be satisfied by fetching a
    different public panel. Unknown assemblies and symbolic calls need review.
    """
    try:
        build = normalize_build(locus["genome_build"])
        chrom, pos, ref, alt = canonical_allele(locus["chrom"], locus["pos"], locus["ref"], locus["alt"])
        request = None
        if source is not None:
            name, sep, kind = source.rpartition("_")
            if not sep or kind not in ("exome", "genome") or name not in DATASET_BUILDS:
                return None
            request = name
        dataset = population_dataset(build, request)
    except (KeyError, ValueError):
        return None
    return {"chrom": chrom, "pos": pos, "ref": ref, "alt": alt, "genome_build": build, "dataset": dataset}
