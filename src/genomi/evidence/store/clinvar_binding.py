"""A run pins one public ClinVar release, independently of research and population data."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ...active_genome_index.observations import normalize_allele
from ...runtime.libraries import manager
from .clinvar_index import index_metadata, install_index_views, validate_index
from .constants import SHARED_EVIDENCE_ALIAS

ALIAS = "public_clinvar"
BINDING_KEY = "managed_clinvar"


def prepare_import(db: sqlite3.Connection, schema: str, *, materialize: bool = False) -> bool:
    """Project normalized keys for reads. Only import or matching may persist them."""
    if not db.execute(f"""
        select 1 from {schema}.metadata where key = 'clinvar_source'
        and not exists (select 1 from {schema}.metadata where key = 'clinvar_normalized_sequences' and value = 'true')
    """).fetchone():
        return False
    db.create_function("clinvar_allele", 1, normalize_allele, deterministic=True)
    if materialize:
        # Keep row IDs and their gene and rsID links in the caller's transaction.
        db.execute(f"""
            update {schema}.clinvar_variants set ref = clinvar_allele(ref), alt = clinvar_allele(alt)
            where ref <> clinvar_allele(ref) or alt <> clinvar_allele(alt)
        """)
        db.execute(f"insert or replace into {schema}.metadata values ('clinvar_normalized_sequences', 'true')")
    else:
        db.execute(f"""
            create temp view clinvar_variants as
            select rowid, chrom, pos, clinvar_allele(ref) as ref, clinvar_allele(alt) as alt,
                   genome_build, clinvar_id, allele_id, clinical_significance, review_status,
                   conditions, gene_info, hgvs, raw_info_json, source_path, source_version, imported_at
            from {schema}.clinvar_variants
        """)
    return True


def binding_for(db: sqlite3.Connection, schema: str = "main") -> dict[str, Any] | None:
    if not db.execute(f"select 1 from {schema}.sqlite_master where type='table' and name='metadata'").fetchone():
        return None
    row = db.execute(f"select value from {schema}.metadata where key = ?", (BINDING_KEY,)).fetchone()
    return json.loads(row[0]) if row else None


def snapshot(metadata: dict[str, Any]) -> dict[str, Any]:
    return {"build": metadata["clinvar_genome_build"], "sha256": metadata["clinvar_source_sha256"]}


def attach_index(db: sqlite3.Connection, binding: dict[str, Any]) -> None:
    path = manager.clinvar_index_path(binding["build"], binding["sha256"])
    if manager.verified_clinvar_index(binding["build"], binding["sha256"]) is None:
        raise FileNotFoundError("The pinned ClinVar index is missing or incomplete. Run ClinVar matching to rebuild it.")
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    db.execute(f"attach database ? as {ALIAS}", (uri,))
    if not validate_index(index_metadata(db, ALIAS), binding["build"], binding["sha256"]):
        raise ValueError("ClinVar index does not match the pinned release")


def attached_metadata(db: sqlite3.Connection) -> dict[str, Any] | None:
    schemas = {row[1] for row in db.execute("pragma database_list")}
    if ALIAS not in schemas:
        return None
    metadata = index_metadata(db, ALIAS)
    binding = binding_for(db)
    if not binding and SHARED_EVIDENCE_ALIAS in schemas:
        binding = binding_for(db, SHARED_EVIDENCE_ALIAS)
    if binding and binding.get("imported_at") and snapshot(metadata) == {
        "build": binding["build"], "sha256": binding["sha256"]
    }:
        metadata["clinvar_imported_at"] = binding["imported_at"]
    return metadata


def install_attached_views(db: sqlite3.Connection) -> bool:
    metadata = attached_metadata(db)
    if metadata is None:
        return False
    install_index_views(db, ALIAS, metadata)
    return True
