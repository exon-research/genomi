"""Verify and reclaim one explicitly selected run's duplicate ClinVar import."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from ...runtime.external import file_metadata
from ...runtime.libraries import manager
from ...runtime.sqlite_support import connect_readonly_sqlite, connect_sqlite
from . import clinvar_binding
from .clinvar_import import _clinvar_materialization_lock
from .clinvar_index import index_metadata, install_index_views
from .connection import _drop_linked_shared_views, _ensure_schema, _schema_is_current, _upsert_metadata, connect_evidence

_IMPORT_KEYS = (
    "clinvar_source", "clinvar_source_header", "clinvar_source_version",
    "clinvar_genome_build", "clinvar_max_records", "clinvar_gene_index", "clinvar_rsid_index",
)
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
            if name == "metadata" and row[0] in (*_IMPORT_KEYS, clinvar_binding.BINDING_KEY):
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


def _reclaim(db: sqlite3.Connection) -> None:
    # A committed switch is usable even when a reader delays the checkpoint.
    # A second invocation can finish reclaiming the free pages safely.
    if db.execute("pragma main.freelist_count").fetchone()[0]:
        db.execute("vacuum main")
    if db.execute("pragma main.wal_checkpoint(truncate)").fetchone()[0]:
        raise RuntimeError("ClinVar linked. Close active readers and repeat compaction to reclaim space.")
    if db.execute("pragma main.quick_check").fetchone()[0] != "ok":
        raise RuntimeError("Evidence database integrity check failed")


def _switch(db: sqlite3.Connection, metadata: dict[str, Any] | None, previous: dict[str, Any] | None) -> None:
    db.execute("begin immediate")
    if clinvar_binding.binding_for(db) != previous:
        raise RuntimeError("ClinVar binding changed before compaction")
    private = _private_digest(db)
    if metadata is not None:
        binding = _verify_copy(db, metadata)
        if manager.current_clinvar_index(binding["build"]) != metadata:
            raise RuntimeError("Installed ClinVar release changed during compaction")
        # VACUUM replays index definitions. Their table names must refer to
        # main, not the temporary projections used for the comparison.
        _drop_linked_shared_views(db)
        for table in _TABLES:
            db.execute(f"delete from main.{table}")
        db.executemany("delete from main.metadata where key = ?", ((key,) for key in _IMPORT_KEYS))
        _upsert_metadata(db, clinvar_binding.BINDING_KEY, binding)
    else:
        if not previous or _local_import(db):
            raise RuntimeError("ClinVar binding changed before compaction")
        clinvar_binding.attach_index(db, previous)
    if _private_digest(db) != private:
        raise RuntimeError("Retained evidence differs. Rolling back compaction.")
    db.commit()
    _reclaim(db)
    if _private_digest(db) != private:
        raise RuntimeError("Retained evidence changed during compaction")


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
            return result
        local = _local_import(db)
        if local == {key: metadata[key] for key in _IMPORT_KEYS}:
            _switch(db, metadata, previous)
        else:
            # Local custom, partial or historical imports are not reclaimable.
            _upsert_metadata(db, clinvar_binding.BINDING_KEY, selected)
    return result


def compact_clinvar(evidence_db: str | Path, *, apply: bool = False) -> dict[str, Any]:
    """Only an explicit apply may publish an index, update a binding or vacuum the database."""
    path = Path(evidence_db).expanduser()
    if not path.is_file() or path.is_symlink():
        raise ValueError("Select an existing evidence database file")
    before = path.stat().st_size
    report: dict[str, Any] = {"evidence_db": str(path), "before_bytes": before}
    metadata = None
    with connect_readonly_sqlite(path) as db:
        local = _local_import(db)
        bound = clinvar_binding.binding_for(db)
        if bound:
            if local:
                return {**report, "status": "skipped", "reason": "separate_local_import"}
            build = bound["build"]
            ready = manager.verified_clinvar_index(build, bound["sha256"]) is not None
            if not ready and manager.installed_clinvar_digest(build) != bound["sha256"]:
                return {**report, "status": "skipped", "reason": "pinned_release_unavailable"}
            if not apply:
                return {**report, "status": "already_shared" if ready else "requires_index"}
        else:
            build = _installed_build(local)
            if not build:
                return {**report, "status": "skipped", "reason": "not_full_installed_clinvar_import"}
            report.update(genome_build=build, source_version=local.get("clinvar_source_version"))
            if not apply:
                metadata = manager.current_clinvar_index(build)
                if metadata is None:
                    return {**report, "status": "requires_index"}
                db.execute("begin")
                _verify_copy(db, metadata)
                return {**report, "status": "verified", "counts": metadata["clinvar_counts"]}

    if bound:
        if not ready:
            manager.materialize_clinvar_index(build)
    else:
        metadata = manager.materialize_clinvar_index(build)["metadata"]
        report["counts"] = metadata["clinvar_counts"]
    with _clinvar_materialization_lock(path), connect_sqlite(path, uri=True) as db:
        _switch(db, metadata, bound)
    after = path.stat().st_size
    return {
        **report, "status": "compacted" if local else "already_shared", "after_bytes": after,
        "reclaimed_bytes": before - after, "retained_data_verified": True,
    }
