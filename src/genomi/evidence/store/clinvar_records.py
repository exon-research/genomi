"""Set-based reads of imported ClinVar records and stored population rows.

ClinVar matching writes one line per observed allele and ClinVar record. These
reads add what the match line leaves out: the ClinVar INFO fields of many
alleles at once, every pathogenic-labelled record of a gene list, and the
population rows already stored for many alleles.
"""

from __future__ import annotations

from ...coordinates import chromosome_aliases

import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

from .connection import (
    _attached_table_exists,
    _ensure_schema,
    _has_attached_shared_evidence,
    _read_metadata,
    connect_evidence,
)
from .constants import DEFAULT_POPULATION_LABEL, SHARED_EVIDENCE_ALIAS
from .helpers import _iter_jsonl

JsonObject = dict[str, Any]
Allele = tuple[str, int, str, str]


def iter_clinvar_matches(matches_path: str | Path) -> Iterator[JsonObject]:
    """Yield each materialized ClinVar match line of one genome."""

    yield from _iter_jsonl(Path(matches_path))


def imported_clinvar_release(evidence_db: str | Path) -> JsonObject:
    """The genome build and release date of the ClinVar records in this evidence store."""

    with connect_evidence(evidence_db) as connection:
        _ensure_schema(connection)
        tables = _clinvar_tables(connection, "clinvar_variants")
        metadata = _read_metadata(connection)
        if "main.clinvar_variants" not in tables and tables:
            metadata = {
                row["key"]: json.loads(row["value"])
                for row in connection.execute(f"select key, value from {SHARED_EVIDENCE_ALIAS}.metadata")
            }
    return {
        "genome_build": metadata.get("clinvar_genome_build"),
        "release": metadata.get("clinvar_source_version"),
    }


def clinvar_info_for_alleles(
    evidence_db: str | Path,
    alleles: Iterable[Allele],
    *,
    genome_build: str,
) -> dict[Allele, JsonObject]:
    """Return the ClinVar INFO fields of each allele that has an imported record."""

    wanted = list(dict.fromkeys(alleles))
    info_by_allele: dict[Allele, JsonObject] = {}
    if not wanted:
        return info_by_allele
    with connect_evidence(evidence_db) as connection:
        _ensure_schema(connection)
        _stage_alleles(connection, wanted)
        try:
            for table in _clinvar_tables(connection, "clinvar_variants"):
                for row in connection.execute(
                    f"""
                    select a.allele_index, cv.raw_info_json
                    from temp._clinvar_record_alleles a
                    cross join {table} as cv indexed by clinvar_variant_idx
                    where cv.chrom = a.chrom and cv.pos = a.pos and cv.ref = a.ref and cv.alt = a.alt
                      and cv.genome_build = ?
                    """,
                    (genome_build,),
                ):
                    info_by_allele.setdefault(wanted[int(row["allele_index"])], json.loads(row["raw_info_json"]))
        finally:
            connection.execute("drop table if exists temp._clinvar_record_alleles")
    return info_by_allele


def iter_clinvar_records_for_genes(
    evidence_db: str | Path,
    genes: Sequence[str],
    *,
    genome_build: str,
    pathogenic_labelled_only: bool,
) -> Iterator[JsonObject]:
    """Yield the imported records of these genes, each with its parsed INFO fields as ``info``.

    ``pathogenic_labelled_only`` keeps the records whose classification names
    pathogenicity: Pathogenic, Likely pathogenic, their combined and qualified
    forms, and conflicting classifications of pathogenicity. The caller
    decides which of them it counts.
    """

    if not genes:
        return
    placeholders = ", ".join("?" for _gene in genes)
    label_filter = "and cv.clinical_significance glob '*athogenic*'" if pathogenic_labelled_only else ""
    with connect_evidence(evidence_db) as connection:
        _ensure_schema(connection)
        for table in _clinvar_tables(connection, "clinvar_variants"):
            gene_table = table.replace("clinvar_variants", "clinvar_variant_genes")
            for row in connection.execute(
                f"""
                select cg.gene_symbol as gene, cv.chrom, cv.pos, cv.ref, cv.alt,
                       cv.clinical_significance, cv.raw_info_json
                from {gene_table} cg
                join {table} cv on cv.rowid = cg.variant_rowid
                where cg.gene_symbol in ({placeholders})
                  and cg.genome_build = ?
                  and cv.genome_build = ?
                  {label_filter}
                """,
                (*[gene.upper() for gene in genes], genome_build, genome_build),
            ):
                record = dict(row)
                record["info"] = json.loads(record.pop("raw_info_json"))
                yield record


def stored_global_population_frequencies(
    evidence_db: str | Path,
    alleles: Iterable[Allele],
    *,
    genome_build: str,
) -> dict[Allele, list[JsonObject]]:
    """Return the whole-population frequency rows already stored for each allele."""

    wanted = list(dict.fromkeys(alleles))
    rows_by_allele: dict[Allele, list[JsonObject]] = {}
    if not wanted:
        return rows_by_allele
    with connect_evidence(evidence_db) as connection:
        _ensure_schema(connection)
        _stage_alleles(connection, wanted, chrom_aliases=True)
        try:
            for table in _clinvar_tables(connection, "population_frequencies"):
                for row in connection.execute(
                    f"""
                    select distinct a.allele_index, pf.source, pf.source_version, pf.allele_frequency,
                           pf.allele_count, pf.allele_number, pf.homozygote_count
                    from temp._clinvar_record_alleles a
                    join {table} pf
                      on pf.chrom = a.chrom and pf.pos = a.pos and pf.ref = a.ref and pf.alt = a.alt
                    where pf.genome_build = ? and pf.population = ?
                    order by a.allele_index, pf.source
                    """,
                    (genome_build, DEFAULT_POPULATION_LABEL),
                ):
                    record = dict(row)
                    rows_by_allele.setdefault(wanted[int(record.pop("allele_index"))], []).append(record)
        finally:
            connection.execute("drop table if exists temp._clinvar_record_alleles")
    return rows_by_allele


def _stage_alleles(connection: sqlite3.Connection, alleles: list[Allele], *, chrom_aliases: bool = False) -> None:
    connection.execute("drop table if exists temp._clinvar_record_alleles")
    connection.execute(
        """
        create temp table _clinvar_record_alleles (
            allele_index integer not null, chrom text not null, pos integer not null,
            ref text not null, alt text not null
        )
        """
    )
    connection.executemany(
        "insert into temp._clinvar_record_alleles(allele_index, chrom, pos, ref, alt) values (?, ?, ?, ?, ?)",
        [
            (allele_index, chrom_value, int(pos), ref, alt)
            for allele_index, (chrom, pos, ref, alt) in enumerate(alleles)
            for chrom_value in (chromosome_aliases(str(chrom)) if chrom_aliases else [str(chrom)])
        ],
    )


def _clinvar_tables(connection: sqlite3.Connection, table: str) -> list[str]:
    """The stores holding rows of ``table``: this genome's and, when linked, the shared one."""

    tables = []
    if connection.execute(f"select 1 from main.{table} limit 1").fetchone() is not None:
        tables.append(f"main.{table}")
    if _has_attached_shared_evidence(connection) and _attached_table_exists(connection, table):
        shared = f"{SHARED_EVIDENCE_ALIAS}.{table}"
        if connection.execute(f"select 1 from {shared} limit 1").fetchone() is not None:
            tables.append(shared)
    return tables
