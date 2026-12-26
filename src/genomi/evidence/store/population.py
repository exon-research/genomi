from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from ...active_genome_index.vcf import parse_info
from ...runtime.external import file_metadata, utc_now
from ...runtime.liftover import normalize_build
from ..gnomad_dataset import canonical_allele, checked_variant, population_dataset
from .allele_evidence import read_allele_evidence
from .gnomad_cache import GnomadLookup
from .constants import (
    DEFAULT_POPULATION_LABEL,
    GNOMAD_API_URL,
    GNOMAD_VARIANT_QUERY,
)
from .helpers import (
    _gnomad_source_label,
    _iter_vcf_records,
    _optional_float_info,
    _optional_float_value,
    _optional_int_info,
    _optional_int_value,
    _population_metadata_key,
    read_vcf_header_metadata,
)
from .connection import (
    _ensure_schema,
    _insert_population_batch,
    _read_metadata,
    _upsert_metadata,
    connect_evidence,
)



def import_population_vcf(
    population_vcf: str | Path,
    evidence_db: str | Path,
    *,
    source: str,
    genome_build: str = "GRCh38",
    source_version: str | None = None,
    population: str = DEFAULT_POPULATION_LABEL,
    af_field: str = "AF",
    ac_field: str = "AC",
    an_field: str = "AN",
    hom_field: str = "nhomalt",
    max_records: int | None = None,
    force: bool = False,
) -> dict[str, Any]:
    population_vcf = Path(population_vcf)
    evidence_db = Path(evidence_db)
    if not population_vcf.exists():
        raise FileNotFoundError(population_vcf)
    evidence_db.parent.mkdir(parents=True, exist_ok=True)
    if not source.strip():
        raise ValueError("source is required")
    if not population.strip():
        raise ValueError("population is required")

    source = source.strip()
    population = population.strip()
    imported_at = utc_now()
    header_metadata = read_vcf_header_metadata(population_vcf)
    effective_source_version = source_version or header_metadata.get("fileDate") or header_metadata.get("source")
    metadata_key = _population_metadata_key(source, genome_build, population)
    cache_expected = {
        "source_file": file_metadata(population_vcf),
        "source": source,
        "source_version": effective_source_version,
        "genome_build": genome_build,
        "population": population,
        "af_field": af_field,
        "ac_field": ac_field,
        "an_field": an_field,
        "hom_field": hom_field,
        "max_records": max_records,
    }

    scanned = 0
    inserted = 0
    with connect_evidence(evidence_db, attach_shared=False) as connection:
        _ensure_schema(connection)
        existing_rows = int(
            connection.execute(
                """
                select count(*) as records
                from population_frequencies
                where source = ? and genome_build = ? and population = ?
                """,
                (source, genome_build, population),
            ).fetchone()["records"]
        )
        metadata = _read_metadata(connection)
        if not force and existing_rows and metadata.get(metadata_key) == cache_expected:
            return {
                "status": "cached",
                "evidence_db": str(evidence_db),
                "source": source,
                "source_version": effective_source_version,
                "genome_build": genome_build,
                "population": population,
                "scanned_records": existing_rows,
                "inserted_alleles": existing_rows,
            }
        if not force and existing_rows:
            raise RuntimeError(
                "evidence DB already contains population rows for this source/build/population with different "
                "source/options; use --force to rebuild"
            )
        if force:
            connection.execute(
                """
                delete from main.population_frequencies
                where source = ? and genome_build = ? and population = ?
                """,
                (source, genome_build, population),
            )
            connection.execute("delete from main.metadata where key = ?", (metadata_key,))

        _upsert_metadata(connection, metadata_key, cache_expected)

        batch: list[tuple[Any, ...]] = []
        for record in _iter_vcf_records(population_vcf):
            scanned += 1
            info = parse_info(record["info"])
            alts = [alt for alt in record["alt"].split(",") if alt not in ("", ".")]
            for alt_index, alt in enumerate(alts):
                batch.append(
                    (
                        record["chrom"],
                        int(record["pos"]),
                        record["ref"],
                        alt,
                        genome_build,
                        source,
                        effective_source_version,
                        population,
                        _optional_int_info(info, ac_field, alt_index),
                        _optional_int_info(info, an_field, alt_index, prefer_scalar=True),
                        _optional_float_info(info, af_field, alt_index),
                        _optional_int_info(info, hom_field, alt_index),
                        json.dumps(info, sort_keys=True),
                        str(population_vcf),
                        imported_at,
                    )
                )
                inserted += 1
            if len(batch) >= 10_000:
                _insert_population_batch(connection, batch)
                connection.commit()
                batch.clear()
            if max_records is not None and scanned >= max_records:
                break
        if batch:
            _insert_population_batch(connection, batch)
        connection.commit()

    return {
        "status": "completed",
        "evidence_db": str(evidence_db),
        "source": source,
        "source_version": effective_source_version,
        "genome_build": genome_build,
        "population": population,
        "scanned_records": scanned,
        "inserted_alleles": inserted,
    }


def query_population_frequency(
    evidence_db: str | Path,
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    *,
    genome_build: str = "GRCh38",
    source: str | None = None,
    population: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    allele = (chrom, pos, ref.upper(), alt.upper())
    evidence = read_allele_evidence(
        Path(evidence_db), [allele], genome_build=genome_build,
        population_source=source, population=population, population_limit=limit,
    )
    return evidence.population_query(0, allele)


def summarize_population_frequency(population_frequency: dict[str, Any]) -> dict[str, Any]:
    records = population_frequency.get("records") or []
    global_rows = [
        _compact_population_record(record)
        for record in records
        if record.get("population") == DEFAULT_POPULATION_LABEL
    ]
    max_af_record = max(
        (record for record in records if record.get("allele_frequency") is not None),
        key=lambda record: float(record["allele_frequency"]),
        default=None,
    )
    homozygote_rows = [
        _compact_population_record(record)
        for record in records
        if (record.get("homozygote_count") or 0) > 0
    ]
    source_counts: Counter[str] = Counter(record.get("source") or "missing" for record in records)
    return {
        "record_count": len(records),
        "global_rows": global_rows,
        "max_allele_frequency_record": _compact_population_record(max_af_record) if max_af_record else None,
        "homozygote_rows": homozygote_rows[:20],
        "homozygote_row_count": len(homozygote_rows),
        "source_counts": source_counts.most_common(),
        "freshness": _population_freshness_summary(records),
    }


def ancestry_group_frequencies(population_frequency: dict[str, Any]) -> dict[str, Any]:
    """The frequency table a reader needs: overall and per genetic-ancestry group.

    gnomAD also splits every group by sex and reports 1000 Genomes and HGDP
    sub-populations; those rows stay in evidence storage and are counted here.
    """

    rows: list[dict[str, Any]] = []
    sex_split_count = 0
    subpopulation_count = 0
    for record in population_frequency.get("records") or []:
        population = str(record.get("population") or "")
        if population in {"XX", "XY"} or population.endswith(("_XX", "_XY")):
            sex_split_count += 1
        elif ":" in population:
            subpopulation_count += 1
        else:
            row = _compact_population_record(record)
            del row["source_version"]
            rows.append(row)
    return {
        "populations": rows,
        "rows_in_evidence_storage": {
            "sex_split": sex_split_count,
            "reference_subpopulation": subpopulation_count,
        },
    }


def _compact_population_record(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": record.get("source"),
        "source_version": record.get("source_version"),
        "population": record.get("population"),
        "allele_frequency": record.get("allele_frequency"),
        "allele_count": record.get("allele_count"),
        "allele_number": record.get("allele_number"),
        "homozygote_count": record.get("homozygote_count"),
    }


def _population_freshness_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    if not records:
        return {
            "status": "not_available",
            "latest_upstream_checked": False,
            "note": "No public population-frequency evidence rows are available for this exact allele.",
        }
    source_snapshots = sorted(
        {
            (
                record.get("source"),
                record.get("source_version"),
                record.get("source_path"),
            )
            for record in records
        },
        key=lambda item: tuple("" if value is None else str(value) for value in item),
    )
    imported_at_values = sorted(
        {
            record.get("imported_at")
            for record in records
            if record.get("imported_at")
        }
    )
    return {
        "status": "available",
        "latest_upstream_checked": False,
        "latest_source_imported_at": imported_at_values[-1] if imported_at_values else None,
        "source_versions": [
            {
                "source": source,
                "source_version": source_version,
                "source_path": source_path,
            }
            for source, source_version, source_path in source_snapshots
        ],
        "note": (
            "Public population-frequency evidence is available for this exact allele. "
            "Use source dates when the user asks for latest evidence."
        ),
    }


def fetch_gnomad_variant(
    evidence_db: str | Path,
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    *,
    dataset: str | None = None,
    genome_build: str = "GRCh38",
    api_url: str = GNOMAD_API_URL,
    force: bool = False,
) -> dict[str, Any]:
    genome_build = normalize_build(genome_build)
    dataset = population_dataset(genome_build, dataset)
    evidence_db = Path(evidence_db)
    lookup = GnomadLookup(canonical_allele(chrom, pos, ref, alt), genome_build, dataset, api_url)
    variant_id = lookup.variant_id
    details = {
        "evidence_db": str(evidence_db),
        "variant_id": variant_id,
        "dataset": dataset,
        "genome_build": genome_build,
    }
    if not force:
        with connect_evidence(evidence_db, attach_shared=False) as connection:
            _ensure_schema(connection)
            if not connection.in_transaction:
                connection.execute("begin")
            cached = lookup.cached(connection)
            if cached is not None:
                return {
                    **details, "status": "cached", "inserted_rows": cached["count"],
                    "found": bool(cached["count"]), "population_frequency": cached,
                }

    # Resolve through the package so test patches of
    # `genomi.evidence._post_graphql` (forwarded onto the store package) apply.
    from . import _post_graphql as _post_graphql_current

    response = _post_graphql_current(
        api_url,
        {
            "query": GNOMAD_VARIANT_QUERY,
            "variables": {
                "variantId": variant_id,
                "dataset": dataset,
            },
        },
    )
    variant = checked_variant(response, lookup.allele)
    imported_at = utc_now()
    batch = _gnomad_population_batch(
        variant,
        dataset=dataset,
        genome_build=genome_build,
        api_url=api_url,
        imported_at=imported_at,
    )
    metadata_payload = {
        "api_url": api_url,
        "dataset": dataset,
        "genome_build": genome_build,
        "variant_id": variant_id,
        "fetched_at_utc": imported_at,
        "validated_response": True,
        "found": variant is not None,
        "inserted_rows": len(batch),
    }

    with connect_evidence(evidence_db, attach_shared=False) as connection:
        _ensure_schema(connection)
        lookup.clear(connection)
        if batch:
            _insert_population_batch(connection, batch)
        result = lookup.read(connection)
        if result["count"] != len(batch):
            raise RuntimeError("gnomAD API response could not be stored consistently.")
        _upsert_metadata(connection, lookup.key, {**metadata_payload, "records_digest": lookup.digest(result)})
        connection.commit()

    return {
        **details, "status": "completed", "inserted_rows": len(batch),
        "found": variant is not None, "population_frequency": result,
    }


def _gnomad_population_batch(
    variant: dict[str, Any] | None,
    *,
    dataset: str,
    genome_build: str,
    api_url: str,
    imported_at: str,
) -> list[tuple[Any, ...]]:
    if variant is None:
        return []

    batch: list[tuple[Any, ...]] = []
    for sequencing_type in ("exome", "genome"):
        data = variant.get(sequencing_type)
        if data is None:
            continue
        source = _gnomad_source_label(dataset, sequencing_type)
        batch.append(
            _gnomad_population_row(
                variant,
                data,
                dataset=dataset,
                genome_build=genome_build,
                source=source,
                population=DEFAULT_POPULATION_LABEL,
                api_url=api_url,
                imported_at=imported_at,
            )
        )
        for population_data in data.get("populations") or []:
            batch.append(
                _gnomad_population_row(
                    variant,
                    population_data,
                    dataset=dataset,
                    genome_build=genome_build,
                    source=source,
                    population=population_data["id"],
                    api_url=api_url,
                    imported_at=imported_at,
                )
            )
    return batch


def _gnomad_population_row(
    variant: dict[str, Any],
    data: dict[str, Any],
    *,
    dataset: str,
    genome_build: str,
    source: str,
    population: str,
    api_url: str,
    imported_at: str,
) -> tuple[Any, ...]:
    ac = _optional_int_value(data.get("ac"))
    an = _optional_int_value(data.get("an"))
    af = _optional_float_value(data.get("af"))
    if af is None and ac is not None and an:
        af = ac / an
    return (
        variant["chrom"],
        int(variant["pos"]),
        variant["ref"],
        variant["alt"],
        genome_build,
        source,
        dataset,
        population,
        ac,
        an,
        af,
        _optional_int_value(data.get("homozygote_count")),
        json.dumps(
            {
                "api": "gnomad_browser_graphql",
                "dataset": dataset,
                "variant_id": variant.get("variant_id"),
                "rsids": variant.get("rsids") or [],
                "source": source,
                "population": population,
            },
            sort_keys=True,
        ),
        api_url,
        imported_at,
    )
