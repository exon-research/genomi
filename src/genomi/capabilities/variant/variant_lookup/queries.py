from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from ....active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ....active_genome_index.record_kinds import RECORD_KIND_REFERENCE_BLOCK
from ....evidence.gnomad_dataset import compatible_frequency_sql, register_frequency_check
from ....evidence.store import clinvar_binding, clinvar_index
from ....evidence.store.helpers import _string_value
from ....runtime.liftover import build_spellings
from ....runtime.sqlite_support import connect_readonly_sqlite
from .parsing import _target_key

JsonObject = dict[str, Any]


def query_identifiers(
    reader: ActiveGenomeIndexReader,
    targets: list[JsonObject],
    *,
    run: JsonObject,
    selection: str,
    include_fail: bool,
    limit: int,
    warnings: list[str],
) -> list[JsonObject]:
    try:
        groups = reader.query_anchors(
            [str(target["rsid"]) for target in targets], limit=limit, pass_only=not include_fail
        )
    except sqlite3.Error:
        warnings.append("active_genome_index_query_failed:sample_context_incomplete")
        return []
    return [
        row
        for target, records in zip(targets, groups, strict=True)
        for row in _enrich_active_genome_index_records(records, run=run, selection=selection, target=target)
    ]


def _query_active_genome_index(
    reader: ActiveGenomeIndexReader,
    *,
    run: JsonObject,
    selection: str,
    target: JsonObject,
    allow_locus_reads: bool,
    include_fail: bool,
    limit: int,
    warnings: list[str],
) -> list[JsonObject]:
    try:
        target_type = target["target_type"]
        pass_only = not include_fail
        if target_type == "rsid":
            return _enrich_active_genome_index_records(
                reader.query_rsid(str(target["rsid"]), limit=limit, pass_only=pass_only),
                run=run,
                selection=selection,
                target=target,
            )
        # AGI queries resolve chromosome aliases in one read, before the limit.
        chrom = str(target["chrom"])
        if target_type == "allele":
            pos = int(target["pos"])
            rows = reader.query_variant(
                chrom, pos, str(target["ref"]), str(target["alt"]), limit=limit, pass_only=pass_only
            )
            if not rows and allow_locus_reads:
                # A reference block is sample context. Callability owns absence.
                rows = [
                    row for row in reader.query_region(chrom, pos, pos, pass_only=pass_only, limit=limit)
                    if row.get("record_kind") == RECORD_KIND_REFERENCE_BLOCK
                ]
        elif allow_locus_reads and target_type in {"locus", "region"}:
            start, end = (target["pos"], target["pos"]) if target_type == "locus" else (target["start"], target["end"])
            rows = reader.query_region(chrom, int(start), int(end), pass_only=pass_only, limit=limit)
        else:
            return []
        return _enrich_active_genome_index_records(rows, run=run, selection=selection, target=target)
    except sqlite3.Error:
        warnings.append("active_genome_index_query_failed:sample_context_incomplete")
    return []


def _enrich_active_genome_index_records(
    rows: list[JsonObject],
    *,
    run: JsonObject,
    selection: str,
    target: JsonObject,
) -> list[JsonObject]:
    output: list[JsonObject] = []
    for record in rows:
        row = dict(record)
        row["agi_id"] = run.get("agi_id")
        row["sample_slug"] = run.get("sample_slug")
        row["agi_source_format"] = run.get("agi_source_format")
        row["agi_source_kind"] = run.get("agi_source_kind")
        row["selection"] = selection
        row["target"] = _target_key(target)
        output.append(row)
    return output


def _clinvar_record(row: sqlite3.Row) -> JsonObject:
    # Read the same row's INFO even when multiple assertions share an allele.
    # Only these fields are public, including on sparse imported references.
    fields = (
        "rsid", "chrom", "pos", "ref", "alt", "genome_build", "clinvar_id", "allele_id",
        "clinical_significance", "review_status", "conditions", "gene_info", "hgvs", "source_version", "imported_at",
    )
    columns = row.keys()
    record = {key: row[key] for key in fields if key in columns}
    if "raw_info_json" in columns:
        info = json.loads(row["raw_info_json"] or "{}")
        if not isinstance(info, dict):
            raise ValueError("Invalid ClinVar INFO")
        identifiers = info.get("CLNDISDB")
        if isinstance(identifiers, list):
            identifiers = ",".join(str(value) for value in identifiers)
        record["condition_identifiers"] = _string_value(identifiers)
    return record


def _query_clinvar_rsid(
    path: Path,
    label: str,
    rsid: str,
    *,
    genome_build: str,
    limit: int,
    warnings: list[str],
) -> list[JsonObject]:
    sql = """
        select cr.rsid, cv.*
        from clinvar_variant_rsids as cr
        join clinvar_variants as cv
          on cv.rowid = cr.variant_rowid
         and cv.genome_build = cr.genome_build
        where cr.genome_build = ? and cr.rsid = ?
        order by cv.imported_at desc, cv.chrom, cv.pos
        limit ?
    """
    return _query_public_rows(path, label, sql, [genome_build, rsid, limit], warnings=warnings)


def _query_clinvar_allele(path: Path, label: str, target: JsonObject, *, limit: int, warnings: list[str]) -> list[JsonObject]:
    sql = """
        select *
        from clinvar_variants
        where chrom = ? and pos = ? and ref = ? and alt = ? and genome_build = ?
        order by imported_at desc
        limit ?
    """
    return _query_public_rows(
        path,
        label,
        sql,
        [target["chrom"], target["pos"], target["ref"], target["alt"], target.get("genome_build") or "GRCh38", limit],
        warnings=warnings,
    )


def _query_clinvar_locus(
    path: Path,
    label: str,
    chrom: str,
    pos: int,
    *,
    genome_build: str,
    limit: int,
    warnings: list[str],
) -> list[JsonObject]:
    sql = """
        select *
        from clinvar_variants
        where chrom = ? and pos = ? and genome_build = ?
        order by imported_at desc
        limit ?
    """
    return _query_public_rows(path, label, sql, [chrom, pos, genome_build, limit], warnings=warnings)


def _query_clinvar_region(
    path: Path,
    label: str,
    chrom: str,
    start: int,
    end: int,
    *,
    genome_build: str,
    limit: int,
    warnings: list[str],
) -> list[JsonObject]:
    sql = """
        select *
        from clinvar_variants
        where chrom = ? and pos between ? and ? and genome_build = ?
        order by pos, imported_at desc
        limit ?
    """
    return _query_public_rows(path, label, sql, [chrom, start, end, genome_build, limit], warnings=warnings)


def _query_population_allele(path: Path, label: str, target: JsonObject, *, limit: int, warnings: list[str]) -> list[JsonObject]:
    genome_build = target.get("genome_build") or "GRCh38"
    builds = build_spellings(genome_build)
    placeholders = ", ".join("?" for _ in builds)
    sql = f"""
        select chrom, pos, ref, alt, genome_build, source, source_version,
               population, allele_count, allele_number, allele_frequency,
               homozygote_count, imported_at
        from population_frequencies
        where chrom = ? and pos = ? and ref = ? and alt = ? and genome_build in ({placeholders})
          and {compatible_frequency_sql(genome_build)}
        order by source, case when population = 'global' then 0 else 1 end, population
        limit ?
    """
    return _query_public_rows(
        path,
        label,
        sql,
        [target["chrom"], target["pos"], target["ref"], target["alt"], *builds, limit],
        warnings=warnings,
    )


def _query_research_variant(path: Path, label: str, target: JsonObject, *, limit: int, warnings: list[str]) -> list[JsonObject]:
    target_id = f"variant:{target.get('genome_build') or 'GRCh38'}:{target['chrom']}-{target['pos']}-{target['ref']}-{target['alt']}"
    return _query_research_by_target_id(path, label, target_type="variant", target_id=target_id, limit=limit, warnings=warnings)


def _query_research_topic(path: Path, label: str, topic: str, *, limit: int, warnings: list[str]) -> list[JsonObject]:
    target_id = "topic:" + " ".join(topic.casefold().split())
    return _query_research_by_target_id(path, label, target_type="topic", target_id=target_id, limit=limit, warnings=warnings)


def _query_research_by_target_id(
    path: Path,
    label: str,
    *,
    target_type: str,
    target_id: str,
    limit: int,
    warnings: list[str],
) -> list[JsonObject]:
    sql = """
        select finding_id, target_type, target_id, chrom, pos, ref, alt, gene, drug, condition, topic,
               genome_build, research_scope, source_title, source_url, source_type, source_published_at,
               source_accessed_at, searched_query, finding_text, finding_summary, finding_type,
               captured_by, captured_at
        from research_findings
        where target_type = ? and target_id = ? and research_scope = 'shared'
        order by source_accessed_at desc, captured_at desc, source_title
        limit ?
    """
    return _query_public_rows(path, label, sql, [target_type, target_id, limit], warnings=warnings)


def _query_public_rows(path: Path, label: str, sql: str, params: list[Any], *, warnings: list[str]) -> list[JsonObject]:
    if not path.exists():
        warnings.append("evidence_store_query_failed:public_context_incomplete")
        return []
    try:
        with _connect_readonly(path) as connection:
            table_match = re.search(r"\bfrom\s+([a-zA-Z_][a-zA-Z0-9_]*)", sql)
            table = table_match.group(1) if table_match else ""
            if table:
                if table.startswith("clinvar_") and label == "clinvar_index":
                    clinvar_index.install_index_views(connection, "main", clinvar_index.index_metadata(connection, "main"))
                elif table.startswith("clinvar_") and (binding := clinvar_binding.binding_for(connection)):
                    clinvar_binding.attach_index(connection, binding)
                    clinvar_binding.install_attached_views(connection)
                elif not _table_exists(connection, table):
                    if table.startswith("clinvar_"):
                        warnings.append("evidence_store_query_failed:public_context_incomplete")
                    return []
                elif table.startswith("clinvar_") and _table_exists(connection, "metadata"):
                    clinvar_binding.prepare_import(connection, "main")
                if table == "population_frequencies":
                    register_frequency_check(connection)
            project = _clinvar_record if table.startswith("clinvar_") else dict
            rows = [project(row) for row in connection.execute(sql, params)]
    except (sqlite3.Error, FileNotFoundError, ValueError):
        warnings.append("evidence_store_query_failed:public_context_incomplete")
        return []
    for row in rows:
        row["evidence_store"] = label
    return rows


def _connect_readonly(path: Path) -> sqlite3.Connection:
    # Absorb brief contention windows when a build commit overlaps with a
    # read. Without this, a reader can race a writer's transaction boundary
    # and fail with "database is locked" even when the build is otherwise
    # well-behaved.
    return connect_readonly_sqlite(path)


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "select 1 from sqlite_master where type in ('table', 'view') and name = ?",
        (name,),
    ).fetchone()
    return row is not None
