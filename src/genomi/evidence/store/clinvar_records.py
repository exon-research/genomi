"""Set-based reads of imported ClinVar records and stored population rows.

ClinVar matching writes one line per observed allele and ClinVar record.
Allele-wide reads collect all reports, including those on records that
would not themselves qualify for the screen.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

from ...active_genome_index.observations import normalize_allele
from ...coordinates import chromosome_aliases
from ...runtime.liftover import build_spellings
from ..gnomad_dataset import API_PROVENANCE_SQL, GNOMAD_API, compatible_frequency_sql
from .connection import (
    _attached_table_exists,
    _ensure_schema,
    _has_attached_shared_evidence,
    _clinvar_cache_identity,
    connect_evidence,
)
from .constants import DEFAULT_POPULATION_LABEL, SHARED_EVIDENCE_ALIAS
from .helpers import _iter_jsonl

JsonObject = dict[str, Any]
Allele = tuple[str, int, str, str]
COMPACT_INFO_FIELDS = ("AF_ESP", "AF_EXAC", "AF_TGP", "CLNSIGCONF", "CN", "MC", "RS", "SVTYPE")


def has_sites_only_source(release: JsonObject) -> bool:
    """Both writers check eight columns per row. A capped import can leave rows unchecked."""
    digest = release.get("source_sha256")
    return (
        release.get("max_records") is None
        and isinstance(digest, str)
        and re.fullmatch("[0-9a-f]{64}", digest) is not None
    )


def project_info(info: JsonObject, fields: Sequence[str] = COMPACT_INFO_FIELDS) -> JsonObject:
    """Preserve VCF text and flags exactly, including dots and unsplit allele vectors."""
    return {field: info[field] for field in fields if field in info}


def iter_clinvar_matches(matches_path: str | Path, *, full_info: bool = False) -> Iterator[JsonObject]:
    """Read one genome's matches. Keep ordinary evidence consumers on the compact projection."""
    for match in _iter_jsonl(Path(matches_path)):
        record = match["clinvar"]
        if not full_info and "info" in record:
            record["info"] = project_info(record["info"])
        yield match


def imported_clinvar_release(evidence_db: str | Path, *, matched: JsonObject | None = None) -> JsonObject:
    """Read the stored identity, keeping a mismatched release out of downstream annotations."""
    with connect_evidence(evidence_db) as connection:
        _ensure_schema(connection)
        identity = _clinvar_cache_identity(connection)
    if matched is not None and identity != matched:
        raise ClinVarReleaseChanged
    release = {"genome_build": identity["genome_build"], "release": identity["source_version"]}
    if identity.get("source_sha256"):
        release["source_sha256"] = identity["source_sha256"]
    return release


class ClinVarReleaseChanged(ValueError):
    """The imported library no longer matches the one used to find alleles."""


def clinvar_info_for_alleles(
    evidence_db: str | Path,
    alleles: Iterable[Allele],
    *,
    genome_build: str,
) -> dict[Allele, list[JsonObject]]:
    """Return every source record's INFO for each exact allele in this release."""

    wanted = list(dict.fromkeys(alleles))
    info_by_allele: dict[Allele, list[JsonObject]] = {}
    if not wanted:
        return info_by_allele
    with connect_evidence(evidence_db) as connection:
        _ensure_schema(connection)
        # Preserve the caller's allele keys while probing the canonical index.
        probes = ((chrom, pos, normalize_allele(ref), normalize_allele(alt)) for chrom, pos, ref, alt in wanted)
        _stage_alleles(connection, probes)
        try:
            for row in connection.execute(
                """
                select a.allele_index, cv.clinvar_id, cv.raw_info_json
                from temp._clinvar_record_alleles a
                cross join clinvar_variants as cv
                where cv.chrom = a.chrom and cv.pos = a.pos and cv.ref = a.ref and cv.alt = a.alt
                  and cv.genome_build = ?
                order by a.allele_index, cv.clinvar_id, cv.raw_info_json
                """,
                (genome_build,),
            ):
                allele = wanted[int(row["allele_index"])]
                info_by_allele.setdefault(allele, []).append({
                    "clinvar_id": row["clinvar_id"], "info": json.loads(row["raw_info_json"]),
                })
        finally:
            connection.execute("drop table if exists temp._clinvar_record_alleles")
    return info_by_allele


def iter_clinvar_records_for_genes(
    evidence_db: str | Path,
    genes: Sequence[str],
    *,
    genome_build: str,
    pathogenic_labelled_only: bool,
    info_genes: Sequence[str] | None = None,
) -> Iterator[JsonObject]:
    """Yield imported records, optionally limiting INFO decoding to selected genes.

    ``pathogenic_labelled_only`` keeps the records whose classification names
    pathogenicity: Pathogenic, Likely pathogenic, their combined and qualified
    forms, and conflicting classifications of pathogenicity. The caller
    decides which of them it counts.
    """

    if not genes:
        return
    placeholders = ", ".join("?" for _gene in genes)
    label_filter = "and cv.clinical_significance glob '*athogenic*'" if pathogenic_labelled_only else ""
    # The shared ClinVar view decompresses a block when raw_info_json is
    # evaluated. A lazy CASE avoids that cost for label-only reporting rules.
    info = "cv.raw_info_json"
    info_params = [gene.upper() for gene in info_genes or ()]
    if info_params:
        wanted = ", ".join("?" for _ in info_params)
        info = f"case when cg.gene_symbol in ({wanted}) then cv.raw_info_json end"
    elif info_genes is not None:
        info = "null"
    with connect_evidence(evidence_db) as connection:
        _ensure_schema(connection)
        for row in connection.execute(
            f"""
            select cg.gene_symbol as gene, cv.gene_info, cv.genome_build, cv.chrom, cv.pos, cv.ref, cv.alt,
                   cv.clinical_significance, {info} as raw_info_json
            from clinvar_variant_genes cg
            join clinvar_variants cv on cv.rowid = cg.variant_rowid
            where cg.gene_symbol in ({placeholders})
              and cg.genome_build = ?
              and cv.genome_build = ?
              {label_filter}
            """,
            (*info_params, *[gene.upper() for gene in genes], genome_build, genome_build),
        ):
            record = dict(row)
            raw = record.pop("raw_info_json")
            if raw is not None:
                record["info"] = json.loads(raw)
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
    with connect_evidence(evidence_db, attach_clinvar=False) as connection:
        _ensure_schema(connection)
        _stage_alleles(connection, wanted)
        try:
            builds = build_spellings(genome_build)
            placeholders = ", ".join("?" for _ in builds)
            for table in _population_tables(connection):
                for row in connection.execute(
                    f"""
                    select distinct a.allele_index, pf.source, pf.source_version, pf.allele_frequency,
                           pf.allele_count, pf.allele_number, pf.homozygote_count,
                           {API_PROVENANCE_SQL} as provider
                    from temp._clinvar_record_alleles a
                    join {table} pf
                      on pf.chrom = a.chrom and pf.pos = a.pos and pf.ref = a.ref and pf.alt = a.alt
                    where pf.genome_build in ({placeholders}) and pf.population = ?
                      and {compatible_frequency_sql(genome_build)}
                    order by a.allele_index, pf.source, pf.source_version, pf.allele_frequency,
                             pf.allele_count, pf.allele_number, pf.homozygote_count
                    """,
                    (*builds, DEFAULT_POPULATION_LABEL),
                ):
                    record = dict(row)
                    if record.pop("provider") == GNOMAD_API:
                        record["reported_by"] = GNOMAD_API
                    rows_by_allele.setdefault(wanted[int(record.pop("allele_index"))], []).append(record)
        finally:
            connection.execute("drop table if exists temp._clinvar_record_alleles")
    return rows_by_allele


def _stage_alleles(connection: sqlite3.Connection, alleles: Iterable[Allele]) -> None:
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
        (
            (allele_index, chrom_value, int(pos), ref, alt)
            for allele_index, (chrom, pos, ref, alt) in enumerate(alleles)
            for chrom_value in chromosome_aliases(str(chrom))
        ),
    )


def _population_tables(connection: sqlite3.Connection) -> list[str]:
    """Population rows may come from both the run and a shared evidence store."""
    table = "population_frequencies"

    tables = []
    if connection.execute(f"select 1 from main.{table} limit 1").fetchone() is not None:
        tables.append(f"main.{table}")
    if _has_attached_shared_evidence(connection) and _attached_table_exists(connection, table):
        shared = f"{SHARED_EVIDENCE_ALIAS}.{table}"
        if connection.execute(f"select 1 from {shared} limit 1").fetchone() is not None:
            tables.append(shared)
    return tables
