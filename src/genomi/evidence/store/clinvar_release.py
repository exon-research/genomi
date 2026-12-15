"""Release provenance for follow-up queries on imported ClinVar evidence."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ...runtime.libraries import manager
from ...runtime.sqlite_support import connect_readonly_sqlite
from .clinvar_binding import binding_for
from .connection import _linked_shared_evidence_path, _local_clinvar_import


def clinvar_library_for_build(genome_build: str) -> str:
    return (
        "clinvar-grch37"
        if str(genome_build or "").strip().lower() in {"grch37", "hg19"}
        else "clinvar-grch38"
    )


def installed_release(build: str) -> str | None:
    return manager.installed_version(clinvar_library_for_build(build)).get("release")


@dataclass(frozen=True)
class StoredRelease:
    version: str | None
    digest: str | None = None
    available: bool = True

    def stale(self, version: str | None, digest: str | None) -> bool:
        if not self.available:
            return True
        if self.digest and digest:
            return self.digest != digest
        return bool(self.version and version and self.version != version)


def stored_release(
    path: Path, build: str, *, include_linked: bool = False
) -> StoredRelease | None:
    if not path.is_file():
        return None
    try:
        with connect_readonly_sqlite(path) as db:
            if binding := binding_for(db):
                if binding["build"] != build:
                    return None
                digest = binding["sha256"]
                metadata = manager.verified_clinvar_index(build, digest)
                if metadata is None:
                    return StoredRelease(None, digest, available=False)
                return StoredRelease(metadata["clinvar_source_version"], digest)
            if include_linked and not _local_clinvar_import(db):
                linked = _linked_shared_evidence_path(db, path)
                return stored_release(linked, build) if linked else None
            facts = {
                key: json.loads(value)
                for key, value in db.execute(
                    "select key, value from metadata where key in ('clinvar_genome_build', 'clinvar_source_version')"
                )
            }
            if not facts and db.execute(
                "select 1 from main.clinvar_variants where genome_build = ? limit 1", (build,)
            ).fetchone():
                return StoredRelease(None)
    except (sqlite3.Error, ValueError):
        return None
    if facts.get("clinvar_genome_build") == build:
        return StoredRelease(facts.get("clinvar_source_version"))
    return None
