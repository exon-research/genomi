"""ClinVar records a variant lookup can read from one local release."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ....evidence.store.clinvar_compaction import _local_import
from ....evidence.store.clinvar_release import installed_release, stored_release
from ....evidence.store.constants import CLINVAR_RSID_INDEX_RULE_SET_VERSION
from ....runtime.libraries import manager as library_manager
from ....runtime.sqlite_support import connect_readonly_sqlite
from .parsing import _chrom_aliases, _dedupe_records
from .queries import _query_clinvar_allele, _query_clinvar_locus, _query_clinvar_region, _query_clinvar_rsid

JsonObject = dict[str, Any]


def select_store(
    stores: list[JsonObject], build: str, *, require_current: bool = False,
) -> tuple[JsonObject | None, JsonObject | None]:
    """Use one release for all targets, leaving other stores available for research and frequencies."""
    installed = installed_release(build)
    digest = library_manager.installed_clinvar_digest(build)
    # A lookup may still show a cached record while the library is offline.
    # A recheck must establish that the cache matches the installed bytes.
    if require_current and not (installed and digest):
        return None, None
    fallback = None
    stale = set()
    unavailable = False
    for store in stores:
        release = stored_release(Path(store["path"]), build)
        if release is None:
            continue
        if release.stale(installed, digest):
            unavailable = True
            if release.version:
                stale.add(release.version)
            continue
        if not require_current and store["label"] == "explicit_db" and not release.digest:
            return store, None
        if fallback is None:
            fallback = store
    if digest and (index := library_manager.verified_clinvar_index(build, digest)):
        if require_current and index["clinvar_source_version"] != installed:
            return None, None
        path = library_manager.clinvar_index_path(build, digest)
        return {
            "path": str(path), "label": "clinvar_index", "shared": True,
            "verified_release": installed if index["clinvar_source_version"] == installed else None,
            "rsids_indexed": True,
        }, None
    if fallback and installed and digest:
        try:
            with connect_readonly_sqlite(fallback["path"]) as db:
                local = _local_import(db)
        except (OSError, sqlite3.Error, ValueError):
            local = {}
        if (
            local.get("clinvar_source_sha256") == digest and local.get("clinvar_source_version") == installed
            and local.get("clinvar_genome_build") == build and local.get("clinvar_max_records", 0) is None
        ):
            rsids = local.get("clinvar_rsid_index")
            indexed = isinstance(rsids, dict) and (
                rsids.get("rule_set_version") == CLINVAR_RSID_INDEX_RULE_SET_VERSION
                and all(rsids.get(key) == local.get(key) for key in (
                    "clinvar_source", "clinvar_source_version", "clinvar_genome_build",
                ))
            )
            fallback = {**fallback, "verified_release": installed, "rsids_indexed": indexed}
        elif require_current:
            return None, None
    if not fallback and (unavailable or installed or digest):
        return None, {"installed": installed, "stored": sorted(stale)}
    return fallback, None


def query_targets(
    targets: list[JsonObject],
    store: JsonObject | None,
    *,
    genome_build: str,
    limit: int,
    warnings: list[str],
) -> JsonObject:
    by_rsid: list[JsonObject] = []
    by_allele: list[JsonObject] = []
    by_locus: list[JsonObject] = []
    if store:
        path, label = Path(store["path"]), store["label"]
        for target in targets:
            kind = target["target_type"]
            if kind == "rsid":
                by_rsid.extend(_query_clinvar_rsid(
                    path, label, target["rsid"], genome_build=genome_build, limit=limit, warnings=warnings,
                ))
                continue
            for chrom in _chrom_aliases(target["chrom"]):
                if kind == "allele":
                    by_allele.extend(_query_clinvar_allele(
                        path, label, {**target, "chrom": chrom}, limit=limit, warnings=warnings,
                    ))
                elif kind == "locus":
                    by_locus.extend(_query_clinvar_locus(
                        path, label, chrom, target["pos"], genome_build=genome_build, limit=limit, warnings=warnings,
                    ))
                elif kind == "region":
                    by_locus.extend(_query_clinvar_region(
                        path, label, chrom, target["start"], target["end"],
                        genome_build=genome_build, limit=limit, warnings=warnings,
                    ))

    release = (store or {}).get("verified_release")
    if any(target["target_type"] == "rsid" for target in targets) and not (store or {}).get("rsids_indexed"):
        release = None
    metadata = {}
    if release and targets and not warnings:
        metadata["clinvar_verified_release"] = release
    elif store and targets and not (by_rsid or by_allele or by_locus):
        metadata["clinvar_release_gap"] = {"reason": "incomplete_or_unverified_index"}
    keys = ("evidence_store", "chrom", "pos", "ref", "alt", "clinvar_id")
    return {
        **metadata,
        "clinvar_by_rsid": _dedupe_records(by_rsid, (*keys, "rsid")),
        "clinvar_by_allele": _dedupe_records(by_allele, keys),
        "clinvar_by_locus": _dedupe_records(by_locus, keys),
    }
