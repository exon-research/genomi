from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ...runtime.external import file_metadata
from ...runtime.libraries import manager
from ...runtime.sqlite_support import connect_sqlite
from ..gnomad_dataset import register_frequency_check

from . import clinvar_binding
from .clinvar_index import IncompleteClinVarRelease, require_cached_build
from .constants import (
    RESEARCH_FINDING_COLUMNS,
    SHARED_EVIDENCE_ALIAS,
    SHARED_EVIDENCE_TABLES,
    SQLITE_BUSY_TIMEOUT_SECONDS,
)


_PRIVATE_SAMPLE_CONTEXT_TABLES = {
    "sample_qc": {
        "columns": (
            ("sample_id", "text not null"),
            ("agi_path", "text not null"),
            ("genome_build", "text not null"),
            ("input_type", "text not null"),
            ("has_reference_blocks", "integer not null"),
            ("has_depth", "integer not null"),
            ("has_genotype_quality", "integer not null"),
            ("absence_claims_allowed", "integer not null"),
            ("summary_json", "text not null"),
            ("evidence_boundaries_json", "text not null"),
            ("created_at", "text not null"),
        ),
        "primary_key": ("agi_path", "genome_build"),
        "indexes": (),
    },
    "genotype_support": {
        "columns": (
            ("agi_path", "text not null"),
            ("chrom", "text not null"),
            ("pos", "integer not null"),
            ("ref", "text not null"),
            ("alt", "text not null"),
            ("genome_build", "text not null"),
            ("support_status", "text not null"),
            ("evidence_class", "text not null"),
            ("genotype", "text"),
            ("zygosity", "text"),
            ("depth", "integer"),
            ("genotype_quality", "integer"),
            ("filter", "text"),
            ("raw_json", "text not null"),
            ("created_at", "text not null"),
        ),
        "primary_key": ("agi_path", "chrom", "pos", "ref", "alt", "genome_build"),
        "indexes": (
            "create index if not exists genotype_support_variant_idx "
            "on genotype_support(chrom, pos, ref, alt, genome_build)",
        ),
    },
    "region_callability": {
        "columns": (
            ("agi_path", "text not null"),
            ("region", "text not null"),
            ("chrom", "text not null"),
            ("start", "integer not null"),
            ("end", "integer not null"),
            ("genome_build", "text not null"),
            ("callability_status", "text not null"),
            ("covered_fraction", "real not null"),
            ("can_support_negative_claim", "integer not null"),
            ("evidence_class", "text not null"),
            ("raw_json", "text not null"),
            ("created_at", "text not null"),
        ),
        "primary_key": ("agi_path", "region", "genome_build"),
        "indexes": (
            "create index if not exists region_callability_region_idx "
            "on region_callability(chrom, start, end, genome_build)",
        ),
    },
}



def connect_evidence(
    path: str | Path, *, attach_shared: bool = True, attach_clinvar: bool = True,
    clinvar_build: str | None = None,
) -> sqlite3.Connection:
    # WAL lets concurrent readers (e.g. classify_region_callability while
    # match_clinvar_variants is still writing) coexist with a single writer
    # instead of immediately failing with "database is locked". The busy
    # timeout above absorbs the brief checkpoint windows.
    connection = connect_sqlite(
        path,
        timeout_seconds=SQLITE_BUSY_TIMEOUT_SECONDS,
        create_parent=True,
        wal=True,
        uri=True,
    )
    register_frequency_check(connection)
    if attach_shared:
        try:
            _attach_linked_shared_evidence(connection, Path(path), attach_clinvar, clinvar_build)
        except Exception:
            connection.close()
            raise
    return connection


def init_evidence_db(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect_evidence(path, attach_shared=False) as connection:
        _ensure_schema(connection)
        connection.commit()
    return {
        "evidence_db": str(path),
    }


def _attach_linked_shared_evidence(
    connection: sqlite3.Connection, evidence_db: Path, attach_clinvar: bool, clinvar_build: str | None,
) -> None:
    shared_path = _linked_shared_evidence_path(connection, evidence_db)
    if shared_path is not None:
        connection.execute(f"attach database ? as {SHARED_EVIDENCE_ALIAS}", (str(shared_path.resolve()),))
    if not attach_clinvar:
        return
    binding = clinvar_binding.binding_for(connection)
    local = not binding and _local_clinvar_import(connection)
    if not binding and not local:
        if shared_path is not None:
            binding = clinvar_binding.binding_for(connection, SHARED_EVIDENCE_ALIAS)
        if not binding and clinvar_build:
            if metadata := manager.current_clinvar_index(clinvar_build):
                binding = clinvar_binding.snapshot(metadata)
    if binding:
        clinvar_binding.attach_index(connection, binding)
    elif local or (shared_path is not None and _attached_table_exists(connection, "metadata")):
        # Validate local and linked releases on ClinVar reads only. Private
        # evidence and forced replacement of a bad import must stay available.
        schema = "main" if local else SHARED_EVIDENCE_ALIAS
        imported = {
            key: json.loads(value)
            for key, value in connection.execute(
                f"select key, value from {schema}.metadata where key in ('clinvar_genome_build', 'clinvar_source_header')"
            )
        }
        if build := imported.get("clinvar_genome_build"):
            require_cached_build(imported, build)


def _linked_shared_evidence_path(connection: sqlite3.Connection, evidence_db: Path) -> Path | None:
    if not evidence_db.exists():
        return None
    try:
        metadata_rows = connection.execute(
            "select key, value from main.metadata where key in ('source_evidence_db', 'shared_evidence_db')"
        ).fetchall()
    except sqlite3.OperationalError:
        return None
    metadata = {row["key"]: json.loads(row["value"]) for row in metadata_rows}
    for key in ("source_evidence_db", "shared_evidence_db"):
        value = metadata.get(key)
        if not value:
            continue
        candidate = Path(str(value))
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        if candidate.exists() and candidate.resolve() != evidence_db.resolve():
            return candidate
    return None


def _local_clinvar_import(connection: sqlite3.Connection) -> bool:
    # A ClinVar import replaces the whole release, including records removed
    # upstream. Only use a linked store when there is no local import.
    return _metadata_key_exists(connection, "clinvar_source")


def _install_linked_shared_views(connection: sqlite3.Connection, *, materialize_clinvar: bool = False) -> None:
    managed = clinvar_binding.install_attached_views(connection)
    local_clinvar = _local_clinvar_import(connection)
    if local_clinvar and not managed:
        clinvar_binding.prepare_import(connection, "main", materialize=materialize_clinvar)
    if not _has_attached_shared_evidence(connection):
        return
    for table in SHARED_EVIDENCE_TABLES:
        if not _attached_table_exists(connection, table):
            continue
        if table.startswith("clinvar_"):
            # All three tables must come from a single release: variant_rowid
            # is meaningful only within the database that produced it.
            if not (managed or local_clinvar):
                if table == "clinvar_variants" and _attached_table_exists(connection, "metadata"):
                    clinvar_binding.prepare_import(connection, SHARED_EVIDENCE_ALIAS, materialize=materialize_clinvar)
                connection.execute(
                    f"create temp view if not exists {table} as select rowid, * from {SHARED_EVIDENCE_ALIAS}.{table}"
                )
            continue
        connection.execute(
            f"""
            create temp view {table} as
            select rowid, * from main.{table}
            union all
            select rowid, * from {SHARED_EVIDENCE_ALIAS}.{table}
            """
        )
    if _attached_table_exists(connection, "research_findings") and _main_table_exists(connection, "research_findings"):
        # A linked database only supplies shared citations. Never inherit a private owner.
        # A synced finding can be corrected in either store. Prefer the latest capture
        # of a shared ID, keeping the local copy on a tie. captured_at is written in UTC.
        shared_columns = ", ".join(
            "null as research_agi_id" if column == "research_agi_id" else f"shared.{column}"
            for column in RESEARCH_FINDING_COLUMNS
        )
        local_columns = ", ".join(f"local.{column}" for column in RESEARCH_FINDING_COLUMNS)
        connection.execute("drop view if exists temp.research_findings")
        connection.execute(
            f"""
            create temp view research_findings as
            select {local_columns}
            from main.research_findings as local
            where local.research_scope != 'shared' or not exists (
                select 1
                from {SHARED_EVIDENCE_ALIAS}.research_findings as shared
                where shared.finding_id = local.finding_id and shared.research_scope = 'shared'
                  and shared.captured_at > local.captured_at
            )
            union all
            select {shared_columns}
            from {SHARED_EVIDENCE_ALIAS}.research_findings as shared
            where shared.research_scope = 'shared'
              and not exists (
                select 1
                from main.research_findings as local
                where local.finding_id = shared.finding_id and local.research_scope = 'shared'
                  and local.captured_at >= shared.captured_at
              )
            """
        )


def _drop_linked_shared_views(connection: sqlite3.Connection) -> None:
    for table in (*SHARED_EVIDENCE_TABLES, "research_findings"):
        connection.execute(f"drop view if exists temp.{table}")


def _has_attached_shared_evidence(connection: sqlite3.Connection) -> bool:
    return any(row["name"] == SHARED_EVIDENCE_ALIAS for row in connection.execute("pragma database_list"))


def _attached_table_exists(connection: sqlite3.Connection, table: str) -> bool:
    row = connection.execute(
        f"select 1 from {SHARED_EVIDENCE_ALIAS}.sqlite_master where type = 'table' and name = ?",
        (table,),
    ).fetchone()
    return row is not None


def _main_table_exists(connection: sqlite3.Connection, table: str) -> bool:
    row = connection.execute(
        "select 1 from main.sqlite_master where type = 'table' and name = ?",
        (table,),
    ).fetchone()
    return row is not None


def _read_metadata(connection: sqlite3.Connection) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if _has_attached_shared_evidence(connection) and _attached_table_exists(connection, "metadata"):
        metadata.update(
            {
                row["key"]: json.loads(row["value"])
                for row in connection.execute(
                    f"""
                    select key, value from {SHARED_EVIDENCE_ALIAS}.metadata
                    where (key glob 'clinvar_*' and ?)
                       or key like 'population_%'
                       or key like 'gnomad_%'
                    """,
                    (not _local_clinvar_import(connection),),
                )
            }
        )
    metadata.update(
        {
            row["key"]: json.loads(row["value"])
            for row in connection.execute("select key, value from main.metadata")
        }
    )
    metadata.pop(clinvar_binding.BINDING_KEY, None)
    if managed := clinvar_binding.attached_metadata(connection):
        metadata = {key: value for key, value in metadata.items() if not key.startswith("clinvar_")}
        metadata.update(managed)
    return metadata


def _clinvar_cache_identity(connection: sqlite3.Connection) -> dict[str, Any]:
    metadata = _read_metadata(connection)
    record_count = metadata.get("clinvar_counts", {}).get("alleles")
    if record_count is None:
        record_count = connection.execute("select count(*) from clinvar_variants").fetchone()[0]
        if record_count != metadata.get("clinvar_imported_alleles", record_count):
            raise IncompleteClinVarRelease("Stored allele count differs from the ClinVar import.")
    return {
        "source": metadata.get("clinvar_source"),
        **({"source_sha256": metadata["clinvar_source_sha256"]} if "clinvar_source_sha256" in metadata else {}),
        "source_version": metadata.get("clinvar_source_version"),
        "genome_build": metadata.get("clinvar_genome_build"),
        "max_records": metadata.get("clinvar_max_records"),
        "record_count": record_count,
    }


@contextmanager
def _clinvar_snapshot(path: Path, expected: dict[str, Any]) -> Iterator[sqlite3.Connection]:
    """Check the release used for the manifest before opening any output for writing."""
    with connect_evidence(path) as connection:
        # Large match batches must be able to spill their temporary tables.
        connection.execute("pragma temp_store = file")
        _ensure_schema(connection)
        if not connection.in_transaction:
            connection.execute("begin")
        if _clinvar_cache_identity(connection) != expected:
            raise RuntimeError("ClinVar release changed before matching. Retry with the current release.")
        yield connection


def _ensure_schema(connection: sqlite3.Connection, *, materialize_clinvar: bool = False) -> None:
    _drop_linked_shared_views(connection)
    if _schema_is_current(connection):
        _install_linked_shared_views(connection, materialize_clinvar=materialize_clinvar)
        return
    _drop_noncurrent_private_sample_context_tables(connection)
    connection.executescript(
        """
        create table if not exists metadata (
            key text primary key,
            value text not null
        );

        create table if not exists clinvar_variants (
            chrom text not null,
            pos integer not null,
            ref text not null,
            alt text not null,
            genome_build text not null,
            clinvar_id text,
            allele_id text,
            clinical_significance text,
            review_status text,
            conditions text,
            gene_info text,
            hgvs text,
            raw_info_json text not null,
            source_path text not null,
            source_version text,
            imported_at text not null
        );

        create index if not exists clinvar_variant_idx
          on clinvar_variants(chrom, pos, ref, alt, genome_build);
        create index if not exists clinvar_id_idx
          on clinvar_variants(clinvar_id);

        create table if not exists clinvar_variant_genes (
            gene_symbol text not null,
            variant_rowid integer not null,
            genome_build text not null,
            primary key (gene_symbol, variant_rowid)
        );
        create index if not exists clinvar_variant_genes_gene_idx
          on clinvar_variant_genes(gene_symbol, genome_build);

        create table if not exists clinvar_variant_rsids (
            rsid text not null,
            variant_rowid integer not null,
            genome_build text not null,
            primary key (rsid, variant_rowid)
        );
        create index if not exists clinvar_variant_rsids_rsid_idx
          on clinvar_variant_rsids(rsid, genome_build);

        create table if not exists population_frequencies (
            chrom text not null,
            pos integer not null,
            ref text not null,
            alt text not null,
            genome_build text not null,
            source text not null,
            source_version text,
            population text not null,
            allele_count integer,
            allele_number integer,
            allele_frequency real,
            homozygote_count integer,
            raw_info_json text not null,
            source_path text not null,
            imported_at text not null
        );
        create index if not exists population_frequency_variant_idx
          on population_frequencies(chrom, pos, ref, alt, genome_build);
        create index if not exists population_frequency_source_idx
          on population_frequencies(source, population, genome_build);

        create table if not exists research_findings (
            finding_id text primary key,
            target_type text not null,
            target_id text not null,
            chrom text,
            pos integer,
            ref text,
            alt text,
            gene text,
            drug text,
            condition text,
            topic text,
            genome_build text,
            research_scope text not null default 'shared',
            research_agi_id text,
            source_title text not null,
            source_url text not null,
            source_type text,
            source_published_at text,
            source_accessed_at text not null,
            searched_query text,
            finding_text text not null,
            finding_summary text,
            finding_type text,
            captured_by text not null,
            captured_at text not null,
            raw_json text not null
        );
        create index if not exists research_findings_target_idx
          on research_findings(target_type, target_id, genome_build);
        create index if not exists research_findings_url_idx
          on research_findings(source_url);
        """
    )
    _ensure_private_sample_context_tables(connection)
    _ensure_research_finding_columns(connection)
    if _metadata_key_exists(connection, "schema_version"):
        connection.execute("delete from main.metadata where key = 'schema_version'")
    _install_linked_shared_views(connection, materialize_clinvar=materialize_clinvar)


def _schema_is_current(connection: sqlite3.Connection) -> bool:
    if not _table_has_columns(connection, "metadata", ("key", "value")):
        return False
    if _metadata_key_exists(connection, "schema_version"):
        return False
    for table in ("clinvar_variants", "clinvar_variant_genes", "clinvar_variant_rsids", "population_frequencies"):
        if not _table_has_any_columns(connection, table):
            return False
    if not _table_has_columns(connection, "research_findings", RESEARCH_FINDING_COLUMNS):
        return False
    for table in _PRIVATE_SAMPLE_CONTEXT_TABLES:
        if not _table_has_columns(connection, table, _private_sample_context_column_names(table)):
            return False
    return True


def _table_has_any_columns(connection: sqlite3.Connection, table: str) -> bool:
    return bool(tuple(row["name"] for row in connection.execute(f"pragma table_info({table})")))


def _table_has_columns(connection: sqlite3.Connection, table: str, columns: tuple[str, ...]) -> bool:
    existing = {str(row["name"]) for row in connection.execute(f"pragma table_info({table})")}
    return bool(existing) and set(columns).issubset(existing)


def _metadata_key_exists(connection: sqlite3.Connection, key: str) -> bool:
    try:
        row = connection.execute("select 1 from main.metadata where key = ? limit 1", (key,)).fetchone()
    except sqlite3.OperationalError:
        return False
    return row is not None


def _drop_noncurrent_private_sample_context_tables(connection: sqlite3.Connection) -> None:
    for table in _PRIVATE_SAMPLE_CONTEXT_TABLES:
        existing = tuple(row["name"] for row in connection.execute(f"pragma table_info({table})"))
        if existing and existing != _private_sample_context_column_names(table):
            connection.execute(f"drop table {table}")


def _ensure_private_sample_context_tables(connection: sqlite3.Connection) -> None:
    for table, spec in _PRIVATE_SAMPLE_CONTEXT_TABLES.items():
        connection.execute(_private_sample_context_create_sql(table, spec))
        for index_sql in spec["indexes"]:
            connection.execute(str(index_sql))


def _private_sample_context_column_names(table: str) -> tuple[str, ...]:
    spec = _PRIVATE_SAMPLE_CONTEXT_TABLES[table]
    return tuple(str(column[0]) for column in spec["columns"])


def _private_sample_context_create_sql(table: str, spec: dict[str, Any]) -> str:
    lines = [f"{name} {definition}" for name, definition in spec["columns"]]
    primary_key = ", ".join(str(column) for column in spec["primary_key"])
    lines.append(f"primary key ({primary_key})")
    body = ",\n            ".join(lines)
    return f"create table if not exists {table} (\n            {body}\n        )"


def _ensure_research_finding_columns(connection: sqlite3.Connection) -> None:
    existing = {
        str(row["name"])
        for row in connection.execute("pragma table_info(research_findings)")
    }
    # Existing private notes have no verified owner. A path alone cannot establish one.
    for column in ("drug", "condition", "topic", "research_agi_id"):
        if column not in existing:
            connection.execute(f"alter table research_findings add column {column} text")
    if "research_scope" not in existing:
        connection.execute("alter table research_findings add column research_scope text not null default 'shared'")


def _upsert_metadata(connection: sqlite3.Connection, key: str, value: Any) -> None:
    connection.execute(
        """
        insert into metadata(key, value) values(?, ?)
        on conflict(key) do update set value = excluded.value
        """,
        (key, json.dumps(value, sort_keys=True)),
    )


def _clinvar_import_cache(
    connection: sqlite3.Connection,
    evidence_db: Path,
    clinvar_vcf: Path,
    genome_build: str,
    source_version: str | None,
    max_records: int | None,
    *,
    source_sha256: str,
) -> dict[str, Any] | None:
    metadata = {
        row["key"]: json.loads(row["value"])
        for row in connection.execute("select key, value from metadata where key like 'clinvar_%'")
    }
    if not metadata:
        return None
    if metadata.get("clinvar_source_sha256") != source_sha256:
        return None
    if metadata.get("clinvar_source") != file_metadata(clinvar_vcf):
        return None
    if metadata.get("clinvar_source_version") != source_version:
        return None
    if metadata.get("clinvar_genome_build") != genome_build:
        return None
    require_cached_build(metadata, genome_build)
    if "clinvar_max_records" in metadata and metadata.get("clinvar_max_records") != max_records:
        return None

    row = connection.execute("select count(*) as records from clinvar_variants").fetchone()
    inserted = int(row["records"])
    if not inserted or inserted != metadata.get("clinvar_imported_alleles"):
        return None
    upgraded = clinvar_binding.prepare_import(connection, "main", materialize=True)
    return {
        "status": "completed" if upgraded else "cached",
        "evidence_db": str(evidence_db),
        "source": str(clinvar_vcf),
        "source_version": source_version,
        "genome_build": genome_build,
        "scanned_records": inserted,
        "inserted_alleles": inserted,
    }


def _insert_clinvar_batch(connection: sqlite3.Connection, batch: list[tuple[Any, ...]]) -> None:
    connection.executemany(
        """
        insert into main.clinvar_variants(
            chrom, pos, ref, alt, genome_build, clinvar_id, allele_id,
            clinical_significance, review_status, conditions, gene_info,
            hgvs, raw_info_json, source_path, source_version, imported_at
        )
        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        batch,
    )


def _insert_gene_index_batch(connection: sqlite3.Connection, batch: list[tuple[str, int, str]]) -> None:
    connection.executemany(
        """
        insert or ignore into main.clinvar_variant_genes(gene_symbol, variant_rowid, genome_build)
        values (?, ?, ?)
        """,
        batch,
    )


def _insert_rsid_index_batch(connection: sqlite3.Connection, batch: list[tuple[str, int, str]]) -> None:
    connection.executemany(
        """
        insert or ignore into main.clinvar_variant_rsids(rsid, variant_rowid, genome_build)
        values (?, ?, ?)
        """,
        batch,
    )


def _insert_population_batch(connection: sqlite3.Connection, batch: list[tuple[Any, ...]]) -> None:
    connection.executemany(
        """
        insert into main.population_frequencies(
            chrom, pos, ref, alt, genome_build, source, source_version, population,
            allele_count, allele_number, allele_frequency, homozygote_count,
            raw_info_json, source_path, imported_at
        )
        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        batch,
    )


def _insert_research_batch(connection: sqlite3.Connection, batch: list[tuple[Any, ...]]) -> None:
    written = connection.executemany(
        """
        insert into main.research_findings(
            finding_id, target_type, target_id, chrom, pos, ref, alt, gene,
            drug, condition, topic, genome_build, research_scope, research_agi_id, source_title, source_url,
            source_type, source_published_at,
            source_accessed_at, searched_query, finding_text, finding_summary,
            finding_type, captured_by, captured_at, raw_json
        )
        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        on conflict(finding_id) do update set
            target_type = excluded.target_type,
            target_id = excluded.target_id,
            chrom = excluded.chrom,
            pos = excluded.pos,
            ref = excluded.ref,
            alt = excluded.alt,
            gene = excluded.gene,
            drug = excluded.drug,
            condition = excluded.condition,
            topic = excluded.topic,
            genome_build = excluded.genome_build,
            research_scope = excluded.research_scope,
            source_title = excluded.source_title,
            source_url = excluded.source_url,
            source_type = excluded.source_type,
            source_published_at = excluded.source_published_at,
            source_accessed_at = excluded.source_accessed_at,
            searched_query = excluded.searched_query,
            finding_text = excluded.finding_text,
            finding_summary = excluded.finding_summary,
            finding_type = excluded.finding_type,
            captured_by = excluded.captured_by,
            captured_at = excluded.captured_at,
            raw_json = excluded.raw_json
        where research_findings.research_scope = excluded.research_scope
          and research_findings.research_agi_id is excluded.research_agi_id
        """,
        batch,
    )
    if written.rowcount != len(batch):
        raise ValueError("The supplied finding identifier cannot be updated in this scope. Omit it for a new finding.")
