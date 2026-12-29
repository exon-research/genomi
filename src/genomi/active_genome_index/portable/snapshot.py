"""Rebuild a clean revision, and validate a staged revision against local DDL."""

from __future__ import annotations

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

from .._agi_readiness import _active_genome_index_readiness_from_connection
from .._agi_schema import (
    SCHEMA_VERSION,
    _create_query_indexes,
    _insert_source_header_lines,
    _reset_schema,
    _upsert_metadata,
    read_header_from_active_genome_index,
)
from ..depth_storage import store_depth
from ..integrity import verify_evidence
from ..reader import ActiveGenomeIndexNeed, open_reader
from ..source_intake import multi_records
from ..track_validation import validate_tracks
from .container import require
from .metadata import portable_header, portable_label, portable_metadata, validate_metadata

_OPTIONAL_TRACKS = {"agi_original_filters", "agi_member_identity"}


def _tables(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute("select name from sqlite_master where type='table'")}


def _initialize(db: sqlite3.Connection, tables: set[str]) -> None:
    _reset_schema(db)
    if "agi_members" in tables:
        multi_records.initialize(db)
        # Do not invent identity evidence for tracks never materialized.
        for table in _OPTIONAL_TRACKS - tables:
            db.execute(f"drop table {table}")
    if "agi_depth_blocks" in tables:
        store_depth(db, 0, ())
    from .. import read_capture
    if read_capture.TABLES & tables:
        read_capture.initialize(db)
    from .. import genome_tracks
    if genome_tracks.TABLES & tables:
        genome_tracks.initialize(db)
    require(_tables(db) == tables, "unsupported_backup_tables")


def _index(db: sqlite3.Connection, tables: set[str]) -> None:
    _create_query_indexes(db)
    if "agi_members" in tables:
        multi_records.create_indexes(db)


def _copy_rows(db: sqlite3.Connection, tables: set[str]) -> None:
    # All identifiers come from the schema created locally above. Explicit
    # rowids preserve the links from original filters to their exact records.
    db.create_function("portable_label", 1, portable_label)
    for table in sorted(tables - {"metadata", "source_header_lines"}):
        columns = [row[1] for row in db.execute(f"pragma main.table_info({table})")]
        select = []
        for column in columns:
            if column in {"sample_name", "sample_id", "pair_key"}:
                select.append(f"case when instr({column},'/') or instr({column},'\\') "
                              f"then portable_label({column}) else {column} end")
            else:
                select.append(column)
        db.execute(f"insert into main.{table}(rowid,{','.join(columns)}) "
                   f"select rowid,{','.join(select)} from origin.{table}")


def _signature(path: Path) -> tuple:
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def make_snapshot(run: dict, target: Path) -> dict:
    """Avoid carrying deleted pages, local paths, grants, or other users."""
    path = Path(run["agi_path"])
    before = _signature(path)
    reader = open_reader(
        path, need=ActiveGenomeIndexNeed.REFERENCE,
        expected_artifact_sha256=run["agi_artifact_sha256"],
        expected_snapshot_id=run["agi_snapshot_id"],
    )
    require(reader.complete and reader.readiness.get("agi_record_limit") is None
            and reader.readiness.get("agi_sample_count", 1) == 1, "complete_snapshot_required")
    with reader.for_personal_evidence().connect() as original:
        tables = _tables(original) - {"sqlite_stat1", "sqlite_stat4"}
        data = _active_genome_index_readiness_from_connection(original)["metadata"]
        header = portable_header(read_header_from_active_genome_index(original))
    require(data["agi_snapshot_id"] == run["agi_snapshot_id"], "backup_input_changed")
    metadata = portable_metadata(data, run, header)
    validate_metadata(metadata, header, multi="agi_members" in tables)
    with closing(sqlite3.connect(target)) as db:
        _initialize(db, tables)
        # Disk-backed sorting keeps peak memory independent of WGS call count.
        db.execute("pragma temp_store=file")
        reader.attach_to(db, "origin")
        _copy_rows(db, tables)
        _insert_source_header_lines(db, header)
        for key, value in sorted(metadata.items()):
            _upsert_metadata(db, key, value)
        _index(db, tables)
        db.commit()
    require(before == _signature(path), "backup_input_changed")
    return inspect_snapshot(target)


def _schema(db: sqlite3.Connection) -> list[tuple]:
    return [tuple(row) for row in db.execute(
        "select type,name,tbl_name,sql from sqlite_master order by type,name"
    )]


@contextmanager
def checked_snapshot(path: Path, *, allow_upgrade: bool = False):
    """Check the exact schema before reading any records from an external DB."""
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("pragma trusted_schema=off")
        db.execute("pragma query_only=on")
        db.row_factory = sqlite3.Row
        tables = _tables(db)
        with closing(sqlite3.connect(":memory:")) as local:
            _initialize(local, tables)
            _index(local, tables)
            require(_schema(db) == _schema(local), "unsupported_backup_schema")
        state = _active_genome_index_readiness_from_connection(db)
        metadata = state["metadata"]
        # Only the preceding portable format shares the exact current DDL.
        # A migration candidate is never made available as a queryable index.
        version = metadata.get("schema_version")
        upgrade = (allow_upgrade and SCHEMA_VERSION == 13 and version == 12
                   and state["reason"] == "active_genome_index_needs_migration"
                   and not state["missing_objects"] and not state["missing_metadata"])
        if "agi_members" in tables and state["reason"] == "active_genome_index_needs_reparse":
            # Distinguish inconsistent member declarations from an authentic
            # legacy group. Complete snapshots are validated in verify_evidence.
            validate_tracks(db, tables)
        require(type(version) is int and (state["complete"] or upgrade), "complete_snapshot_required")
        header = read_header_from_active_genome_index(db)
        validate_metadata(metadata, header, multi="agi_members" in tables)
        verify_evidence(db, metadata["agi_member_digests"])
        yield db, state


def inspect_snapshot(path: Path) -> dict:
    with checked_snapshot(path) as (_, state):
        return state["metadata"]
