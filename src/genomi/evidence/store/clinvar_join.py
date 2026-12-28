"""Join approved, reader-staged alleles to the indexed ClinVar reference."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...clinvar_match_model import MATCH_BASIS_TRIMMED_SAMPLE, match_basis_sql_expression
from ...coordinates import chromosome_aliases, trim_allele
from .clinvar_match_provenance import _write_clinvar_match_rows


def _sample_probes(pos: int, ref: str, alt: str) -> str:
    """A null probe keeps the original key. A second probe must describe a different representation."""
    shortened = trim_allele(pos, ref, alt)
    return json.dumps([None, shortened]) if shortened else "[null]"


@contextmanager
def _use_release_index(connection: sqlite3.Connection) -> Iterator[None]:
    # Without ANALYZE, SQLite may copy the full release (including INFO on
    # local imports) to a covering index for one join. Both release formats
    # already index (chrom, pos). INDEXED BY cannot name an index on a view.
    automatic = connection.execute("pragma automatic_index").fetchone()[0]
    if automatic:
        connection.execute("pragma automatic_index=off")
    try:
        yield
    finally:
        if automatic:
            connection.execute("pragma automatic_index=on")


def _write_clinvar_active_genome_index_direct_matches(
    reader: ActiveGenomeIndexReader,
    connection: sqlite3.Connection,
    handle: Any,
    *,
    pass_only: bool,
    max_records: int | None,
    genome_build: str,
    max_evidence_per_allele: int | None,
    source_format: str | None,
    clinvar_sites_only: bool,
    cross_build: bool = False,
    include_trimmed_sample_alleles: bool = False,
    sample_build: str | None = None,
) -> dict[str, int]:
    # Resolve spelling once per contig, not per allele. A mixed release may
    # contain multiple valid spellings of one contig, each with distinct evidence.
    chromosomes = reader.staged_clinvar_chromosomes(connection, cross_build=cross_build)
    if not _stage_chromosome_matches(connection, chromosomes, genome_build):
        return {"matched_alleles": 0, "written_records": 0}
    if include_trimmed_sample_alleles:
        connection.create_function("sample_probes", 3, _sample_probes, deterministic=True)
    joined_sql = _clinvar_index_direct_select_sql(
        cross_build=cross_build, include_trimmed_sample_alleles=include_trimmed_sample_alleles
    )
    if cross_build:
        # The cross-build CTE reads from a pre-populated temp table that
        # ignores pass_only / max_records; those were already applied while
        # staging the lifted rows.
        selection_params: tuple[Any, ...] = ()
    else:
        selection_params = (max_records,) if max_records is not None else ()
    params = (*selection_params, genome_build)
    # Materialization normally needs every matching record. Rank within
    # each observed allele only when the caller requested a sample.
    order = "imported_at desc, clinvar_id, allele_id, chrom, ref, alt, clinvar_info_json"
    selection = f"select * from clinvar_joined order by batch_id, {order}"
    if max_evidence_per_allele is not None:
        params = (*params, max_evidence_per_allele)
        selection = f"""
        select * from (
            select
                row_number() over (partition by batch_id order by {order}) as evidence_rank,
                *
            from clinvar_joined
        )
        where evidence_rank <= ?
        order by batch_id, evidence_rank
        """
    sql = f"""
        {reader.clinvar_match_records_cte_sql(pass_only=pass_only, max_records=max_records, cross_build=cross_build)},
        clinvar_joined as (
            {joined_sql}
        )
        {selection}
        """
    with reader.locus_genotypes() as panel, _use_release_index(connection):
        rows = connection.execute(sql, params)
        return _write_clinvar_match_rows(
            handle,
            rows,
            panel=panel,
            sample_count=reader.readiness.get("agi_sample_count", 1),
            clinvar_sites_only=clinvar_sites_only,
            sample_build=sample_build,
            cache_build=genome_build if cross_build else None,
            default_source_format=source_format,
        )


def _stage_chromosome_matches(
    connection: sqlite3.Connection, chromosomes: list[str], genome_build: str,
) -> bool:
    """Retain only aliases present in this library, with one row per spelling pair."""
    connection.execute("drop table if exists temp.clinvar_chromosome_matches")
    connection.execute(
        """create temp table clinvar_chromosome_matches (
               sample text not null, reference text not null, primary key (sample, reference)
           ) without rowid"""
    )
    aliases = [(chrom, alias) for chrom in chromosomes for alias in chromosome_aliases(chrom)]
    connection.executemany(
        """insert into temp.clinvar_chromosome_matches
           select ?, ? where exists (
               select 1 from clinvar_variants where chrom = ? and genome_build = ?
           )""",
        ((chrom, alias, alias, genome_build) for chrom, alias in aliases),
    )
    return connection.execute("select 1 from temp.clinvar_chromosome_matches limit 1").fetchone() is not None


def _clinvar_index_direct_select_sql(*, cross_build: bool = False, include_trimmed_sample_alleles: bool = False) -> str:
    match_basis = match_basis_sql_expression("r.clinvar_match_mode", cross_build=cross_build)
    probes = ""
    pos, ref, alt = "r.pos", "r.ref", "r.clinvar_match_alt"
    if cross_build:
        ref, alt = "r.lifted_ref", "r.lifted_alt"
    if include_trimmed_sample_alleles:
        # Only called sample alleles can generate probes. Never transform the
        # public keys, and keep the four-column reference index usable.
        probes = """
            cross join json_each(case when r.record_kind = 'variant_call'
                    and length(r.ref) > 1 and length(r.clinvar_match_alt) > 1
                then sample_probes(r.pos, r.ref, r.clinvar_match_alt) else '[null]' end) probe"""
        pos = "coalesce(json_extract(probe.value, '$[0]'), r.pos)"
        ref = "coalesce(json_extract(probe.value, '$[1]'), r.ref)"
        alt = "coalesce(json_extract(probe.value, '$[2]'), r.clinvar_match_alt)"
        match_basis = f"case when probe.value is null then {match_basis} else '{MATCH_BASIS_TRIMMED_SAMPLE}' end"
    where = f"""
              and cv.chrom = names.reference
              and cv.pos = {pos}
              and cv.alt = {alt}
              and (
                  (r.record_kind = 'array_call'
                   and upper(cv.ref) in ('A', 'C', 'G', 'T')
                   and upper(cv.alt) in ('A', 'C', 'G', 'T'))
                  or (r.record_kind = 'variant_call' and cv.ref = {ref})
              )
              and cv.genome_build = ?
        """
    if cross_build:
        # In cross-build mode r.chrom / r.pos are the lifted coords (used by
        # the JOIN); the sample's native coords ride along on
        # sample_chrom_original / sample_pos_original.
        sample_chrom_select = "r.sample_chrom_original as sample_chrom"
        sample_pos_select = "r.sample_pos_original as sample_pos"
        lifted_columns_select = (
            ", r.chrom as lifted_chrom, r.pos as lifted_pos, r.lifted_strand as lifted_strand"
        )
    else:
        sample_chrom_select = "r.chrom as sample_chrom"
        sample_pos_select = "r.pos as sample_pos"
        lifted_columns_select = ", null as lifted_chrom, null as lifted_pos"
    return f"""
            select
                r.clinvar_batch_id as batch_id,
                {match_basis} as match_basis,
                {sample_chrom_select},
                {sample_pos_select},
                r.rsid as sample_rsid,
                r.ref as sample_ref,
                case
                    when r.record_kind = 'array_call' then r.alt
                    else r.clinvar_match_alt
                end as sample_alt,
                case when r.record_kind = 'array_call' then cv.ref else null end as inferred_clinvar_ref,
                case when r.record_kind = 'array_call' then cv.alt else null end as inferred_clinvar_alt,
                r.qual as sample_qual,
                r.filter as sample_filter,
                r.genotype_filter as genotype_filter,
                r.sample_index as sample_index,
                r.sample_name as sample_name,
                r.genotype as genotype,
                r.depth as depth,
                r.genotype_quality as genotype_quality,
                r.agi_record_offset,
                r.ref as agi_record_ref,
                r.alt as agi_record_alt,
                r.format as agi_record_format,
                r.genotype as agi_record_genotype,
                r.record_kind as agi_record_kind,
                r.observed_alleles as agi_record_observed_alleles,
                agi_info_text(r.info) as agi_record_info,
                null as source_format,
                cv.chrom as chrom,
                cv.pos as pos,
                cv.ref as ref,
                cv.alt as alt,
                cv.genome_build as genome_build,
                cv.clinvar_id as clinvar_id,
                cv.allele_id as allele_id,
                cv.clinical_significance as clinical_significance,
                cv.review_status as review_status,
                cv.conditions as conditions,
                cv.raw_info_json as clinvar_info_json,
                cv.gene_info as gene_info,
                cv.hgvs as hgvs,
                cv.source_path as source_path,
                cv.source_version as source_version,
                cv.imported_at as imported_at
                {lifted_columns_select}
            from selected_records r
            join temp.clinvar_chromosome_matches names on names.sample = r.chrom
            {probes}
            cross join clinvar_variants as cv
            where 1 = 1
              {where}
        """
