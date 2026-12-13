"""Release provenance for follow-up queries on imported ClinVar evidence."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ...runtime.libraries import manager
from ...runtime.sqlite_support import connect_readonly_sqlite
from .connection import _linked_shared_evidence_path, _local_clinvar_import


def clinvar_library_for_build(genome_build: str) -> str:
    return (
        "clinvar-grch37"
        if str(genome_build or "").strip().lower() in {"grch37", "hg19"}
        else "clinvar-grch38"
    )


def installed_release(build: str) -> str | None:
    return manager.installed_version(clinvar_library_for_build(build)).get("release")


def stored_release(
    path: Path, build: str, *, include_linked: bool = False
) -> str | None:
    if not path.is_file():
        return None
    try:
        with connect_readonly_sqlite(path) as db:
            if include_linked and not _local_clinvar_import(db):
                linked = _linked_shared_evidence_path(db, path)
                return stored_release(linked, build) if linked else None
            facts = {
                key: json.loads(value)
                for key, value in db.execute(
                    "select key, value from metadata where key in ('clinvar_genome_build', 'clinvar_source_version')"
                )
            }
    except (sqlite3.Error, ValueError):
        return None
    if facts.get("clinvar_genome_build") == build:
        return facts.get("clinvar_source_version")
    return None
