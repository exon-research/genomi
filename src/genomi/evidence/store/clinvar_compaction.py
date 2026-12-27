"""Bind the installed ClinVar release and reclaim verified duplicates during matching."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from ...runtime.external import file_metadata
from ...runtime.libraries import manager
from . import clinvar_binding
from .clinvar_import import _clinvar_materialization_lock
from .clinvar_index import index_metadata, install_index_views
from .connection import _drop_linked_shared_views, _ensure_schema, _schema_is_current, _upsert_metadata, connect_evidence

_IMPORT_KEYS = (
    "clinvar_source", "clinvar_source_sha256", "clinvar_source_header", "clinvar_source_version",
    "clinvar_genome_build", "clinvar_max_records", "clinvar_normalized_sequences",
    "clinvar_gene_index", "clinvar_rsid_index",
)
_LOCAL_KEYS = (*_IMPORT_KEYS, "clinvar_imported_alleles")
_TABLES = {
    "clinvar_variants": (
        "chrom", "pos", "ref", "alt", "genome_build", "clinvar_id", "allele_id",
        "clinical_significance", "review_status", "conditions", "gene_info", "hgvs",
        "raw_info_json", "source_path", "source_version", "imported_at",
    ),
    "clinvar_variant_genes": ("gene_symbol", "variant_rowid", "genome_build"),
    "clinvar_variant_rsids": ("rsid", "variant_rowid", "genome_build"),
}


def _local_import(db: sqlite3.Connection) -> dict[str, Any]:
    return {
        key: json.loads(value)
        for key, value in db.execute("select key,value from main.metadata where key glob 'clinvar_*'")
        if key in _IMPORT_KEYS
    }


def _installed_build(local: dict[str, Any]) -> str | None:
    build = local.get("clinvar_genome_build")
    if build not in ("GRCh37", "GRCh38") or local.get("clinvar_max_records", 0) is not None:
        return None
    status = manager.status(f"clinvar-{build.lower()}")
    if not status["installed"] or local.get("clinvar_source") != file_metadata(status["required_paths"][0]):
        return None
    return build


def _verify_structure(db: sqlite3.Connection) -> None:
    for table, columns in _TABLES.items():
        fields = db.execute(f"pragma main.table_xinfo({table})").fetchall()
        if tuple(row[1] for row in fields) != columns:
            raise ValueError(f"Unexpected columns in {table}")
        if table != "clinvar_variants" and tuple(row[5] for row in fields) != (1, 2, 0):
            raise ValueError(f"Unexpected link key in {table}")
    if db.execute("select 1 from main.sqlite_master where type='trigger' limit 1").fetchone():
        raise ValueError("Cannot compact an evidence store with custom triggers")


def _private_digest(db: sqlite3.Connection) -> bytes:
    """Verify every retained value locally, including private notes. Never log their contents."""
    digest = hashlib.sha256()
    for (name,) in db.execute(
        "select name from main.sqlite_master where type='table' and name not glob 'sqlite_*' order by name"
    ):
        if name in _TABLES:
            continue
        quoted = name.replace('"', '""')
        digest.update(name.encode())
        for row in db.execute(f'select * from main."{quoted}" not indexed'):
            if name == "metadata" and row[0] in (*_LOCAL_KEYS, clinvar_binding.BINDING_KEY):
                continue
            digest.update(repr(tuple(row)).encode())
            digest.update(b"\n")
    return digest.digest()


def _verify_copy(db: sqlite3.Connection, metadata: dict[str, Any]) -> dict[str, Any]:
    """Compare each public row, including raw INFO, duplicate alleles, nulls and both link sets."""
    _verify_structure(db)
    local = _local_import(db)
    if not _installed_build(local) or any(local.get(key) != metadata[key] for key in _IMPORT_KEYS):
        raise ValueError("ClinVar source, options or index provenance differs")
    first = db.execute("select imported_at from main.clinvar_variants limit 1").fetchone()
    if not first:
        raise ValueError("Missing local ClinVar alleles")
    # Each original import had its own time. Preserve that per-run value and
    # require it to account for every row in this import.
    binding = {**clinvar_binding.snapshot(metadata), "imported_at": first[0]}
    clinvar_binding.attach_index(db, binding)
    public = index_metadata(db, clinvar_binding.ALIAS)
    if public != metadata:
        raise ValueError("The public ClinVar index changed during verification")
    install_index_views(db, clinvar_binding.ALIAS, {**metadata, "clinvar_imported_at": first[0]})
    counts = metadata["clinvar_counts"]
    for table, physical, total in (
        ("clinvar_variants", "alleles", counts["alleles"]),
        ("clinvar_variant_genes", "gene_links", counts["gene_links"]),
        ("clinvar_variant_rsids", "rsid_links", counts["rsid_links"]),
    ):
        nlocal = db.execute(f"select count(*) from main.{table}").fetchone()[0]
        npublic = db.execute(f"select count(*) from {clinvar_binding.ALIAS}.{physical}").fetchone()[0]
        if nlocal != total or npublic != total:
            raise ValueError(f"Different ClinVar row counts in {table}")
        same = " and ".join(f"l.{column} is p.{column}" for column in _TABLES[table])
        if table == "clinvar_variants":
            same = "l.rowid = p.rowid and " + same
        matched = db.execute(
            f"select count(*) from main.{table} l cross join temp.{table} p where {same}"
        ).fetchone()[0]
        if matched != total:
            raise ValueError(f"Different content in {table}")
    return binding


def _reclaim(db: sqlite3.Connection) -> bool:
    """Don't stall matching behind an open reader. Retry on the next binding."""
    timeout = db.execute("pragma busy_timeout").fetchone()[0]
    try:
        db.execute("pragma busy_timeout = 0")
        if db.execute("pragma main.wal_checkpoint(truncate)").fetchone()[0]:
            return False
        if db.execute("pragma main.freelist_count").fetchone()[0]:
            db.execute("vacuum main")
            if db.execute("pragma main.wal_checkpoint(truncate)").fetchone()[0]:
                return False
    except sqlite3.OperationalError as exc:
        if (getattr(exc, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return False
        raise
    finally:
        db.execute(f"pragma busy_timeout = {timeout}")
    if db.execute("pragma main.quick_check").fetchone()[0] != "ok":
        raise RuntimeError("Evidence database integrity check failed")
    return True


def _switch(
    db: sqlite3.Connection, metadata: dict[str, Any], previous: dict[str, Any] | None, before_bytes: int,
) -> dict[str, Any]:
    db.execute("begin immediate")
    if clinvar_binding.binding_for(db) != previous:
        raise RuntimeError("ClinVar binding changed before compaction")
    private = _private_digest(db)
    binding = _verify_copy(db, metadata)
    if manager.current_clinvar_index(binding["build"]) != metadata:
        raise RuntimeError("Installed ClinVar release changed during compaction")
    # VACUUM replays index definitions. Their table names must refer to
    # main, not the temporary projections used for the comparison.
    _drop_linked_shared_views(db)
    for table in _TABLES:
        db.execute(f"delete from main.{table}")
    db.executemany("delete from main.metadata where key = ?", ((key,) for key in _LOCAL_KEYS))
    # Commit the retry marker with the switch. A crash after this point
    # leaves a usable binding and no need to repeat the row comparison.
    binding["reclaim_from_bytes"] = before_bytes
    _upsert_metadata(db, clinvar_binding.BINDING_KEY, binding)
    if _private_digest(db) != private:
        raise RuntimeError("Retained evidence differs. Rolling back compaction.")
    db.commit()
    return binding


def _finish_reclaim(db: sqlite3.Connection, path: Path, binding: dict[str, Any]) -> dict[str, Any]:
    version = db.execute("pragma main.data_version").fetchone()[0]
    private = _private_digest(db)
    if not _reclaim(db):
        return {"status": "pending"}
    db.execute("begin immediate")
    # VACUUM runs outside a transaction. A concurrent private edit makes
    # the two digests incomparable. Retry against a stable snapshot.
    if db.execute("pragma main.data_version").fetchone()[0] != version:
        return {"status": "pending"}
    if _private_digest(db) != private:
        raise RuntimeError("Retained evidence changed during compaction")
    if clinvar_binding.binding_for(db) != binding:
        raise RuntimeError("ClinVar binding changed during compaction")
    before = binding.pop("reclaim_from_bytes")
    _upsert_metadata(db, clinvar_binding.BINDING_KEY, binding)
    return {"status": "completed", "reclaimed_bytes": max(0, before - path.stat().st_size)}


def bind_installed_clinvar(path: Path, build: str) -> dict[str, Any]:
    """Pin a complete release and compact only a proven duplicate of this installed import."""
    result = manager.materialize_clinvar_index(build)
    metadata = result["metadata"]
    selected = clinvar_binding.snapshot(metadata)
    with _clinvar_materialization_lock(path), connect_evidence(path, attach_shared=False) as db:
        if not _schema_is_current(db):
            if db.execute("select 1 from main.sqlite_master where type = 'table' limit 1").fetchone():
                raise ValueError("ClinVar matching requires an initialized, current evidence store")
            _ensure_schema(db)
        if manager.installed_clinvar_digest(build) != selected["sha256"]:
            raise RuntimeError("Installed ClinVar release changed before binding")
        previous = clinvar_binding.binding_for(db)
        if previous and all(previous.get(k) == v for k, v in selected.items()):
            binding = previous
        elif _local_import(db) == {key: metadata[key] for key in _IMPORT_KEYS}:
            binding = _switch(db, metadata, previous, path.stat().st_size)
        else:
            # Local custom, partial or historical imports are not reclaimable.
            binding = selected
            if previous and "reclaim_from_bytes" in previous:
                binding["reclaim_from_bytes"] = previous["reclaim_from_bytes"]
            _upsert_metadata(db, clinvar_binding.BINDING_KEY, binding)
            db.commit()
        if "reclaim_from_bytes" in binding:
            result["clinvar_compaction"] = _finish_reclaim(db, path, binding)
    return result
