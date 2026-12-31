"""Bind gnomAD variant identifiers, which do not contain an assembly, to the correct dataset."""

from __future__ import annotations

import math
import re
import sqlite3
from typing import Any

from ..runtime.liftover import normalize_build

# https://github.com/broadinstitute/gnomad-browser/discussions/1061
# https://gnomad.broadinstitute.org/news/2023-11-gnomad-v4-0/
DEFAULT_DATASETS = {"GRCh37": "gnomad_r2_1", "GRCh38": "gnomad_r4"}
DATASET_BUILDS = {"gnomad_r2_1": "GRCh37", "gnomad_r3": "GRCh38", "gnomad_r4": "GRCh38"}
GNOMAD_API = "gnomad_browser_graphql"
API_PROVENANCE_SQL = "case when json_valid(raw_info_json) then json_extract(raw_info_json, '$.api') end"
VALID_FREQUENCY_SQL = "gnomad_frequency_error(allele_count, allele_number, allele_frequency, homozygote_count) is null"
_MAX_COUNT = 2**63 - 1
_AF_TOLERANCE = 2**-23  # Allow Float32 rounding without treating a rare allele as zero.


def register_frequency_check(connection: sqlite3.Connection) -> None:
    """Apply the response checks to previously stored API rows before ranking or LIMIT."""
    connection.create_function("gnomad_frequency_error", 4, _frequency_error, deterministic=True)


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
    """Ignore inconsistent API rows and rows fetched for a different assembly.

    Only constants from the registry above enter SQL. File imports and custom
    sources may carry similar names, so check the stored provenance first.
    """
    try:
        assembly = normalize_build(build)
    except ValueError:
        assembly = None  # Other assemblies can have caller-supplied file imports.
    incompatible = [
        f"(source_version = '{name}' or source_version glob '{name}_*')"
        for name, supported in DATASET_BUILDS.items() if supported != assembly
    ]
    return f"""case
        when ({API_PROVENANCE_SQL}) is not '{GNOMAD_API}' then 1
        else not ({" or ".join(incompatible)}) and {VALID_FREQUENCY_SQL} end"""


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
    error = _frequency_error(record["ac"], record["an"], record.get("af"), record.get("homozygote_count"))
    if error:
        raise RuntimeError(f"gnomAD API {error}")


def _frequency_error(ac: int | None, an: int | None, af: float | None, hom: int | None) -> str | None:
    """Check only the counts for this stratum. Population subsets may overlap."""
    for count in (ac, an, hom):
        if count is not None and (type(count) is not int or not 0 <= count <= _MAX_COUNT):
            return "returned an invalid count."
    if ac is not None and an is not None and ac > an:
        return "allele count exceeds the number of alleles."
    minimum_copies = 2 * (hom or 0)
    if minimum_copies > min(count for count in (ac, an, _MAX_COUNT) if count is not None):
        return "homozygote count exceeds the available allele copies."
    if af is None:
        return None
    if type(af) not in (int, float) or not 0 <= af <= 1 or an == 0:
        return "returned an invalid frequency."
    if an is not None:
        # With AC missing, test whether any integer count could produce AF. Never store an inferred count.
        copies = ac if ac is not None else max(round(af * an), minimum_copies)
        if not math.isclose(af, copies / an, rel_tol=_AF_TOLERANCE):
            return "frequency disagrees with the allele counts."
    elif ac and af:
        # AC / AN decreases with AN. Check the two integers bracketing AC / AF without inferring a stored AN.
        numerator, denominator = af.as_integer_ratio()
        lower = min(ac * denominator // numerator, _MAX_COUNT)
        if not any(math.isclose(af, ac / n, rel_tol=_AF_TOLERANCE) for n in (lower, lower + 1) if n <= _MAX_COUNT):
            return "frequency disagrees with the available counts."
    elif (ac == 0 and af != 0) or (af == 0 and (ac or hom)):
        return "frequency disagrees with the available counts."
    elif af:
        # Even with both counts unknown, a positive frequency requires at least one copy.
        floor = max(1, minimum_copies) / _MAX_COUNT
        if af < floor and not math.isclose(af, floor, rel_tol=_AF_TOLERANCE):
            return "frequency disagrees with the available counts."
    return None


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
