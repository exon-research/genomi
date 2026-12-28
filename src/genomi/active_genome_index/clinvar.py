from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..clinvar_match_model import ClinVarLifters

from ..clinvar_match_model import (
    MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE,
    MATCH_BASIS_EXACT_ALLELE,
    MATCH_BASIS_MULTIALLELIC_ALT,
    lift_probe,
)
from .agi_info import InfoReader
from .filtering import passing_filter_sql
from .vcf import parse_sample
from .record_kinds import RECORD_KIND_ARRAY_CALL, RECORD_KIND_VARIANT_CALL
from .reader import ActiveGenomeIndexReader


JsonObject = dict[str, Any]

# Filter at the record level, before expanding any carried alleles. An omitted
# trailing FT differs from an explicit PASS, but both are eligible.
_PASSING_CALL = passing_filter_sql() + " and " + passing_filter_sql("coalesce(nullif(genotype_filter, ''), '.')")
_SOURCE = "_agi_clinvar_records"
_RECORDS = "temp.selected_active_genome_index_agi_records"
_ALLELES = "temp.selected_active_genome_index_records"


def _genotype_filter(fmt: str, sample: str) -> str | None:
    return parse_sample(fmt, sample).get("FT")


def _carried_alleles(source: str) -> str:
    """Expand one source row at a time without a genome-wide DISTINCT sort.

    Record IDs are unique. Only earlier slots of the same genotype can
    duplicate a probe. Array bases compare without case, literal VCF ALTs
    preserve case for symbolic IDs and breakends.
    """
    array = f"r.record_kind = '{RECORD_KIND_ARRAY_CALL}'"
    return f"""
        select r.*,
            case when {array} then r.record_rowid || ':' || upper(o.value) || ':array'
                 when instr(r.alt, ',') then r.record_rowid || ':' || o.value
                 else cast(r.record_rowid as text) end as clinvar_batch_id,
            case when {array} then '{MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE}'
                 when instr(r.alt, ',') then '{MATCH_BASIS_MULTIALLELIC_ALT}'
                 else '{MATCH_BASIS_EXACT_ALLELE}' end as clinvar_match_mode,
            case when {array} then upper(o.value) else o.value end as clinvar_match_alt
        from {source} r cross join json_each(r.observed_alleles) o
        where (case when {array} then upper(o.value) in ('A', 'C', 'G', 'T')
                    else r.alt not in ('', '.') and o.value <> r.ref
                      and instr(',' || r.alt || ',', ',' || o.value || ',') > 0 end)
          and (o.key = 0 or not exists (
              select 1 from json_each(r.observed_alleles) prior
              where prior.key < o.key and
                  case when {array} then upper(prior.value) = upper(o.value)
                       else prior.value = o.value end
          ))
    """


def stage_clinvar_match_records(reader: ActiveGenomeIndexReader, connection: sqlite3.Connection) -> JsonObject:
    """Expose lazy AGI projections for the lifetime of this single match connection.

    Bind within the existing evidence transaction. Neither the input records
    nor their INFO blocks are copied to the SQLite temporary directory.
    """
    reader.ensure_ready()
    connection.execute(f"attach database ? as {_SOURCE}", (reader.agi_path.resolve().as_uri() + "?mode=ro",))
    _ensure_ready_for_clinvar_match(connection, _SOURCE, reader.agi_path)
    connection.create_function("agi_info_text", 1, InfoReader(connection, staged=True), deterministic=True)
    connection.create_function("agi_genotype_filter", 2, _genotype_filter, deterministic=True)
    connection.execute(f"create temp view agi_info_blocks as select id, payload from {_SOURCE}.info_blocks")
    connection.execute(f"""
        create view {_RECORDS} as
        select rowid as record_rowid, offset as agi_record_offset, chrom, chrom_sort, pos,
               rsid, ref, alt, qual, filter, info, sample_index, sample_name, format, genotype,
               depth, genotype_quality, record_kind, observed_alleles,
               case when instr(format, 'FT') then agi_genotype_filter(format, sample) end as genotype_filter
        from {_SOURCE}.records
        where record_kind in ('{RECORD_KIND_VARIANT_CALL}', '{RECORD_KIND_ARRAY_CALL}')
    """)
    connection.execute(f"create view {_ALLELES} as {_carried_alleles(_RECORDS)}")
    return {"source_format": _source_format(connection, _SOURCE)}


def _records(max_records: int | None) -> str:
    # Limit source rows before evaluating FILTER and sample FT. Sorting only
    # rowids keeps the selection small even for large FORMAT and INFO fields.
    if max_records is None:
        return _RECORDS
    return f"""(select * from {_RECORDS} where record_rowid in (
        select record_rowid from {_RECORDS} order by chrom_sort, pos, record_rowid, sample_index limit ?
    ))"""


def selected_clinvar_match_records_cte_sql(
    *,
    pass_only: bool,
    max_records: int | None,
    cross_build: bool = False,
) -> str:
    if cross_build:
        return f"""
            with selected_records as (
                select a.record_rowid, a.agi_record_offset,
                       a.chrom as sample_chrom_original, a.pos as sample_pos_original,
                       lift.chrom, a.chrom_sort, lift.pos, a.rsid, a.ref, a.alt, a.info,
                       a.qual, a.filter, a.genotype_filter, a.sample_index, a.sample_name,
                       a.format, a.genotype, a.depth, a.genotype_quality, a.record_kind,
                       a.observed_alleles, lift.clinvar_batch_id, lift.clinvar_match_mode,
                       lift.clinvar_match_alt, lift.lifted_ref, lift.lifted_alt, lift.lifted_strand
                from temp.lifted_selected_records lift
                cross join {_RECORDS} a on a.record_rowid = lift.record_rowid
            )
        """
    source = _ALLELES if max_records is None else f"({_carried_alleles(_records(max_records))})"
    predicate = f" where {_PASSING_CALL}" if pass_only else ""
    return f"with selected_records as (select * from {source}{predicate})"


def clinvar_match_counts(
    connection: sqlite3.Connection, *, pass_only: bool, max_records: int | None,
) -> tuple[int, int, int]:
    """Count original records, exclusions and unique per-record probes without a wide intermediate."""
    params = (max_records,) if max_records is not None else ()
    passing = _PASSING_CALL if pass_only else "1"
    total, scanned = connection.execute(
        f"select count(*), count(*) filter (where {passing}) from {_records(max_records)}", params
    ).fetchone()
    cte = selected_clinvar_match_records_cte_sql(pass_only=pass_only, max_records=max_records)
    queried = connection.execute(cte + " select count(*) from selected_records", params).fetchone()[0]
    return scanned, total - scanned, queried


def staged_clinvar_chromosomes(connection: sqlite3.Connection, *, cross_build: bool) -> list[str]:
    """Enumerate spellings without expanding observations for every genotype."""
    table = "temp.lifted_selected_records" if cross_build else _RECORDS
    return [row[0] for row in connection.execute(f"select distinct chrom from {table}")]


def populate_lifted_clinvar_match_records_table(
    connection: sqlite3.Connection,
    *,
    lifter: ClinVarLifters,
    pass_only: bool,
    max_records: int | None,
) -> tuple[int, int]:
    """Retain only probe keys and translated coordinates, fetching the source by record ID."""
    connection.execute("""
        create temp table lifted_selected_records (
            record_rowid integer not null,
            chrom text not null,
            pos integer not null,
            clinvar_batch_id text not null,
            clinvar_match_mode text not null,
            clinvar_match_alt text not null,
            lifted_ref text,
            lifted_alt text not null,
            lifted_strand text not null
        )
    """)
    params = (max_records,) if max_records is not None else ()
    cte = selected_clinvar_match_records_cte_sql(pass_only=pass_only, max_records=max_records)
    rows = connection.execute(cte + """
        select record_rowid, chrom, pos, ref, record_kind, clinvar_batch_id,
               clinvar_match_mode, clinvar_match_alt from selected_records
    """, params)
    dropped = 0

    def projections():
        nonlocal dropped
        for row in rows:
            probe = lift_probe(
                lifter, row["chrom"], int(row["pos"]), row["ref"], row["clinvar_match_alt"],
                array=row["record_kind"] == RECORD_KIND_ARRAY_CALL,
            )
            if probe is None:
                dropped += 1
                continue
            yield (
                row["record_rowid"], probe.chrom, probe.pos, row["clinvar_batch_id"],
                row["clinvar_match_mode"], row["clinvar_match_alt"], probe.ref, probe.alt, probe.strand,
            )

    cursor = connection.executemany(
        "insert into temp.lifted_selected_records values (?, ?, ?, ?, ?, ?, ?, ?, ?)", projections()
    )
    return cursor.rowcount, dropped


def _ensure_ready_for_clinvar_match(connection: sqlite3.Connection, alias: str, agi_path: Path) -> None:
    stats_count = connection.execute(f"select count(*) from {alias}.stats").fetchone()[0]
    index_names = {
        str(row["name"])
        for row in connection.execute(
            f"""
            select name
            from {alias}.sqlite_master
            where type = 'index' and tbl_name = 'records'
            """
        )
    }
    required_indexes = {"records_region_idx", "records_record_kind_idx"}
    missing_indexes = sorted(required_indexes - index_names)
    if stats_count == 0 or missing_indexes:
        details = []
        if stats_count == 0:
            details.append("missing stats rows")
        if missing_indexes:
            details.append(f"missing query indexes: {', '.join(missing_indexes)}")
        raise RuntimeError(
            f"Active Genome Index is incomplete for ClinVar refresh ({agi_path}): "
            f"{'; '.join(details)}. Rebuild the Active Genome Index from the source genome file once."
        )


def _source_format(connection: sqlite3.Connection, alias: str) -> str | None:
    try:
        row = connection.execute(f"select value from {alias}.metadata where key = 'source_format'").fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        parsed = json.loads(str(row["value"]))
    except (TypeError, json.JSONDecodeError):
        parsed = row["value"]
    return str(parsed) if parsed else None
