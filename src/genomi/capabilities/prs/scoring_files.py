from __future__ import annotations

import csv
import gzip
import hashlib
import json
import math
import shutil
import sqlite3
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ...runtime.libraries import manager as library_manager
from ...runtime.sqlite_support import connect_sqlite
from . import accounting, pgs_catalog, source_context
from .score_builds import SUPPORTED_GENOME_BUILDS, normalize_build, validate_coordinate_build

JsonObject = dict[str, Any]
MANIFEST_NAME = "manifest.json"
VARIANTS_DB_NAME = "variants.sqlite"
SOURCE_FILE_NAME = "scoring_file.txt.gz"
USER_AGENT = "Genomi PRS scoring-file importer/0.1"
_MODEL_FLAGS = {"is_haplotype", "is_diplotype", "is_interaction", "is_dominant", "is_recessive"}
_DOSAGE_WEIGHTS = {"dosage_0_weight", "dosage_1_weight", "dosage_2_weight"}


def import_scoring_file(
    *,
    pgs_id: str | None = None,
    genome_build: str = "GRCh38",
    scoring_file: str | Path | None = None,
    scoring_url: str | None = None,
    force: bool = False,
) -> JsonObject:
    requested_build = normalize_build(genome_build)
    if requested_build not in SUPPORTED_GENOME_BUILDS:
        return unsupported_genome_build_result(requested_build)
    authoritative_build = requested_build
    clean_pgs_id = pgs_catalog.normalize_pgs_id(pgs_id)
    rest_metadata: JsonObject = {}
    source_choice: JsonObject = {}
    source_url = scoring_url
    source_path: Path | None = None
    if scoring_file:
        source_path = Path(scoring_file).expanduser()
        if not source_path.exists():
            return {
                "status": "source_unavailable",
                "message": f"Local scoring file not found: {source_path}",
                "source_status": {"source": str(source_path), "error": "file_not_found"},
                "next_actions": [{"action": "provide_existing_scoring_file"}],
            }
        source_choice = _local_source_choice(source_path, requested_build)
    elif source_url:
        source_choice = _explicit_url_source_choice(source_url, requested_build)
    elif clean_pgs_id:
        if not pgs_catalog.is_catalog_id(clean_pgs_id):
            return {
                "status": "invalid_params",
                "message": "Supply a scoring_file for a local score or use a public PGS Catalog identifier.",
            }
        try:
            rest_metadata = pgs_catalog.fetch_rest_metadata(clean_pgs_id)
        except pgs_catalog.SourceUnavailable as exc:
            return pgs_catalog.source_unavailable_result(exc)
        source_choice = pgs_catalog.scoring_file_source_from_metadata(rest_metadata, requested_build)
        if source_choice.get("status") != "available":
            return _catalog_source_unavailable(clean_pgs_id, requested_build, source_choice)
        source_url = str(source_choice.get("url") or "")
        authoritative_build = normalize_build(str(source_choice.get("genome_build") or requested_build))

    if not scoring_file and not source_url:
        return {
            "status": "invalid_params",
            "message": "Provide pgs_id, scoring_file, or scoring_url.",
            "source_urls": source_context.source_urls(),
        }

    # Explicit inputs must pass header and identity checks even on a warm cache.
    if clean_pgs_id and not (scoring_file or scoring_url):
        known_dir = library_manager.prs_scoring_file_dir(clean_pgs_id, authoritative_build)
        if validate_score_cache(known_dir, expected_pgs_id=clean_pgs_id, expected_genome_build=authoritative_build)["valid"] and not force:
            return _already_imported(known_dir, requested_genome_build=requested_build)

    staging_dir: Path | None = None
    try:
        staging_dir = _new_staging_dir(authoritative_build)
        if source_path is not None:
            cached_source = _copy_source(source_path, staging_dir / _source_filename_for(source_path))
            source_label = str(source_path)
            inferred_id = _infer_pgs_id_from_name(source_path)
        else:
            assert source_url is not None
            cached_source = staging_dir / SOURCE_FILE_NAME
            inferred_id = _infer_pgs_id_from_name(Path(urllib.request.url2pathname(source_url)))
            source_label = source_url
            try:
                _download_source(source_url, cached_source)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                return {
                    "status": "source_unavailable",
                    "pgs_id": clean_pgs_id or inferred_id,
                    "genome_build": authoritative_build,
                    "requested_genome_build": requested_build,
                    "source_choice": source_choice,
                    "source_status": {"source": source_url, "error": str(exc)},
                    "source_urls": source_context.source_urls(),
                    "next_actions": [{"action": "retry_later_or_supply_local_scoring_file"}],
                }
        try:
            parsed = parse_scoring_file(cached_source)
            harmonized = parsed["harmonized"]
            source_choice["harmonized"] = harmonized
            field = validate_coordinate_build(
                parsed["metadata"], harmonized=harmonized, genome_build=authoritative_build
            )
            if field:
                source_choice["build_evidence"] = field
        except (OSError, ValueError, UnicodeError) as exc:
            return {
                "status": "invalid_scoring_file",
                "pgs_id": clean_pgs_id or inferred_id,
                "genome_build": authoritative_build,
                "requested_genome_build": requested_build,
                "message": str(exc),
                "source": source_label,
                "source_choice": source_choice,
                "limitations": source_context.limitations(),
                "next_actions": [{"action": "provide_valid_pgs_scoring_file"}],
            }
        if not inferred_id:
            inferred_id = f"CUSTOM-{_short_file_hash(cached_source)}"
        identity = _resolve_score_id(clean_pgs_id, str(parsed.get("pgs_id") or ""), inferred_id)
        if identity.get("status") != "completed":
            return {
                "status": "invalid_scoring_file",
                "pgs_id": clean_pgs_id or parsed.get("pgs_id") or inferred_id,
                "genome_build": authoritative_build,
                "requested_genome_build": requested_build,
                "message": identity["message"],
                "source": source_label,
                "source_choice": source_choice,
                "limitations": source_context.limitations(),
                "next_actions": [{"action": "provide_matching_pgs_id_or_scoring_file"}],
            }
        score_id = str(identity["pgs_id"])
        if not parsed["variants"]:
            return {
                "status": "invalid_scoring_file",
                "pgs_id": score_id,
                "genome_build": authoritative_build,
                "requested_genome_build": requested_build,
                "message": "The scoring file did not contain any usable variant weight rows.",
                "skipped": parsed["skipped"],
                "source": source_label,
                "source_choice": source_choice,
                "limitations": source_context.limitations(),
                "next_actions": [{"action": "provide_valid_pgs_scoring_file"}],
            }
        out_dir = library_manager.prs_scoring_file_dir(score_id, authoritative_build)
        if validate_score_cache(out_dir, expected_pgs_id=score_id, expected_genome_build=authoritative_build)["valid"] and not force:
            return _already_imported(out_dir, requested_genome_build=requested_build)

        db_path = variants_db_path(staging_dir)
        write_variants_db(db_path, parsed["variants"])
        manifest = _manifest(
            score_id=score_id,
            genome_build=authoritative_build,
            requested_genome_build=requested_build,
            score_dir=out_dir,
            source_file=out_dir / cached_source.name,
            source_label=source_label,
            source_choice=source_choice,
            parsed=parsed,
            rest_metadata=rest_metadata,
        )
        _write_json_atomic(manifest_path(staging_dir), manifest)
        if (
            library_manager.publish_prs_scoring_file_cache(
                staging_dir,
                out_dir,
                force=force,
                existing_cache_valid=_publish_target_is_valid(staging_dir),
            )
            == "already_exists"
        ):
            return _already_imported(out_dir, requested_genome_build=requested_build)
        staging_dir = None
    finally:
        if staging_dir is not None and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    return {
        "status": "completed",
        "pgs_id": score_id,
        "genome_build": authoritative_build,
        "requested_genome_build": requested_build,
        "source_choice": source_choice,
        "score_cache": _cache_summary(out_dir, manifest),
        "source_urls": source_context.source_urls(),
        "limitations": source_context.limitations(),
        "next_actions": [{"action": "select_approved_genome_to_check_score_overlap"}],
    }


def _catalog_source_unavailable(pgs_id: str, requested_build: str, source_choice: JsonObject) -> JsonObject:
    reason = str(source_choice.get("reason") or "no_scoring_file_url")
    message = str(source_choice.get("message") or f"No PGS Catalog scoring file URL was available for {pgs_id} on {requested_build}.")
    if reason == "fallback_build_unproven":
        message = (
            f"PGS Catalog only provided a direct/original scoring-file fallback for {pgs_id}, "
            "but its original genome build was not proven by supported catalog metadata."
        )
    return {
        "status": "source_unavailable",
        "pgs_id": pgs_id,
        "genome_build": requested_build,
        "requested_genome_build": requested_build,
        "message": message,
        "source_choice": source_choice,
        "source_urls": source_context.source_urls(),
        "next_actions": [{"action": "supply_scoring_file_or_scoring_url"}],
    }


def _local_source_choice(source_path: Path, genome_build: str) -> JsonObject:
    return {
        "status": "available",
        "path": str(source_path),
        "genome_build": genome_build,
        "requested_genome_build": genome_build,
        "harmonized": False,
        "fallback_used": False,
        "source_kind": "local_scoring_file",
        "build_evidence": "caller_declared_genome_build",
    }


def _explicit_url_source_choice(source_url: str, genome_build: str) -> JsonObject:
    return {
        "status": "available",
        "url": source_url,
        "genome_build": genome_build,
        "requested_genome_build": genome_build,
        "harmonized": False,
        "fallback_used": False,
        "source_kind": "explicit_scoring_url",
        "build_evidence": "caller_declared_genome_build",
    }


def _resolve_score_id(declared_id: str, parsed_id: str, inferred_id: str) -> JsonObject:
    if declared_id and parsed_id and declared_id != parsed_id:
        return {
            "status": "invalid",
            "message": f"Declared pgs_id {declared_id} does not match scoring-file metadata pgs_id {parsed_id}.",
        }
    score_id = declared_id or parsed_id or inferred_id
    return {"status": "completed", "pgs_id": score_id}


def validate_score_cache(
    score_dir: str | Path,
    *,
    expected_pgs_id: str | None = None,
    expected_genome_build: str | None = None,
) -> JsonObject:
    directory = Path(score_dir)
    manifest = read_manifest(directory)
    if not manifest:
        return {"valid": False, "reason": "missing_or_invalid_manifest"}
    manifest_pgs_id = pgs_catalog.normalize_pgs_id(manifest.get("pgs_id"))
    clean_expected_id = pgs_catalog.normalize_pgs_id(expected_pgs_id)
    if not isinstance(manifest.get("pgs_id"), str) or not manifest_pgs_id:
        return {"valid": False, "reason": "invalid_pgs_id", "manifest": manifest}
    if clean_expected_id and manifest_pgs_id != clean_expected_id:
        return {
            "valid": False,
            "reason": "pgs_id_mismatch",
            "manifest": manifest,
            "expected_pgs_id": clean_expected_id,
        }
    manifest_build = normalize_build(str(manifest.get("genome_build") or ""))
    if manifest_build not in SUPPORTED_GENOME_BUILDS:
        return {
            "valid": False,
            "reason": "unsupported_genome_build",
            "manifest": manifest,
            "genome_build": manifest_build,
            "supported_genome_builds": list(SUPPORTED_GENOME_BUILDS),
        }
    if manifest.get("coordinate_basis") not in ("harmonized_pair", "reported_pair"):
        return {"valid": False, "reason": "unverified_coordinate_basis", "manifest": manifest}
    metadata = manifest.get("scoring_file_metadata")
    if not isinstance(metadata, dict):
        return {"valid": False, "reason": "invalid_scoring_file_metadata", "manifest": manifest}
    try:
        validate_coordinate_build(
            metadata, harmonized=manifest.get("coordinate_basis") == "harmonized_pair", genome_build=manifest_build
        )
    except ValueError as exc:
        return {"valid": False, "reason": "coordinate_build_mismatch", "manifest": manifest, "error": str(exc)}
    expected_build = normalize_build(expected_genome_build) if expected_genome_build else ""
    if expected_build and manifest_build != expected_build:
        return {
            "valid": False,
            "reason": "genome_build_mismatch",
            "manifest": manifest,
            "expected_genome_build": expected_build,
        }
    try:
        manifest_variant_count = int(manifest.get("variant_count"))
    except (TypeError, ValueError):
        return {"valid": False, "reason": "manifest_variant_count_invalid", "manifest": manifest}
    if manifest_variant_count <= 0:
        return {"valid": False, "reason": "manifest_variant_count_empty", "manifest": manifest}
    try:
        accounting.source_term_count(manifest_variant_count, manifest.get("skipped"), metadata)
    except ValueError as exc:
        return {"valid": False, "reason": "invalid_score_row_count", "manifest": manifest, "error": str(exc)}
    db_path = variants_db_path(directory)
    if not db_path.exists():
        return {"valid": False, "reason": "missing_variants_db", "manifest": manifest}
    try:
        db_variant_count = _score_variants_row_count(db_path)
    except (OSError, sqlite3.DatabaseError) as exc:
        return {
            "valid": False,
            "reason": "invalid_variants_db",
            "manifest": manifest,
            "error": str(exc),
        }
    if db_variant_count != manifest_variant_count:
        return {
            "valid": False,
            "reason": "variant_count_mismatch",
            "manifest": manifest,
            "manifest_variant_count": manifest_variant_count,
            "db_variant_count": db_variant_count,
        }
    if manifest.get("weight_model") != "additive_per_copy":
        return {"valid": False, "reason": "unverified_weight_model", "manifest": manifest}
    return {
        "valid": True,
        "reason": "valid",
        "manifest": manifest,
        "variant_count": db_variant_count,
    }


def _score_variants_row_count(db_path: Path) -> int:
    required_columns = {
        "variant_index",
        "variant_id",
        "rsid",
        "chrom",
        "pos",
        "effect_allele",
        "other_allele",
        "effect_weight",
        "harmonized",
        "palindromic",
        "source_row_number",
    }
    with connect_sqlite(db_path) as connection:
        columns = {
            str(row[1])
            for row in connection.execute("pragma table_info(score_variants)").fetchall()
        }
        if required_columns - columns:
            raise sqlite3.DatabaseError("score_variants schema is missing required columns")
        # The writer uses a zero-based INTEGER PRIMARY KEY. The term audit
        # uses it to join a dosage back to its original scoring-file row.
        count, first, last = connection.execute(
            "select count(*), min(variant_index), max(variant_index) from score_variants"
        ).fetchone()
        if count and (first != 0 or last != count - 1):
            raise sqlite3.DatabaseError("score variant indices are not contiguous")
    return count


def _new_staging_dir(genome_build: str) -> Path:
    return library_manager.prs_scoring_file_staging_dir(genome_build)


def _write_json_atomic(path: Path, payload: JsonObject) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent, delete=False, mode="w", encoding="utf-8")
    tmp = Path(handle.name)
    try:
        with handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _publish_target_is_valid(staging_dir: Path) -> Callable[[Path], bool]:
    staging_manifest = read_manifest(staging_dir)
    expected_pgs_id = str(staging_manifest.get("pgs_id") or "") or None
    expected_build = str(staging_manifest.get("genome_build") or "") or None

    def is_valid(target_dir: Path) -> bool:
        return bool(
            validate_score_cache(
                target_dir,
                expected_pgs_id=expected_pgs_id,
                expected_genome_build=expected_build,
            )["valid"]
        )

    return is_valid


def list_imported_scores(root: str | Path | None = None) -> JsonObject:
    base = library_manager.prs_scoring_file_root(root=root)
    records: list[JsonObject] = []
    if base.exists():
        for manifest in sorted(base.glob("*/*/manifest.json")):
            validation = validate_score_cache(manifest.parent)
            if validation["valid"]:
                records.append(_cache_summary(manifest.parent, validation["manifest"]))
    return {
        "status": "completed",
        "score_count": len(records),
        "scores": records,
        "reference_dir": str(base),
    }


def resolve_score_cache(
    *,
    pgs_id: str | None = None,
    score_dir: str | Path | None = None,
    genome_build: str = "GRCh38",
) -> JsonObject:
    normalized_build = normalize_build(genome_build)
    if normalized_build not in SUPPORTED_GENOME_BUILDS:
        return unsupported_genome_build_result(normalized_build)
    if score_dir:
        directory = Path(score_dir).expanduser()
    else:
        clean = pgs_catalog.normalize_pgs_id(pgs_id)
        if not clean:
            return _requires_score_import(pgs_id=pgs_id, genome_build=genome_build)
        directory = _score_cache_dir_for_id(clean, normalized_build)
    clean_expected = pgs_catalog.normalize_pgs_id(pgs_id)
    validation = validate_score_cache(
        directory,
        expected_pgs_id=clean_expected or None,
        expected_genome_build=(
            normalized_build
            if not score_dir and directory.name.upper() == normalized_build.upper()
            else None
        ),
    )
    if not validation["valid"]:
        if validation.get("reason") == "unsupported_genome_build":
            result = unsupported_genome_build_result(str(validation.get("genome_build") or normalized_build))
            result["score_dir"] = str(directory)
            result["score_cache_status"] = {
                "installed": False,
                "validation": {key: value for key, value in validation.items() if key != "manifest"},
            }
            return result
        return _requires_score_import(
            pgs_id=pgs_id, genome_build=genome_build, score_dir=directory, requires_score_dir=bool(score_dir)
        )
    manifest = validation["manifest"]
    # Only use the ID again when it would select this exact imported score.
    # A caller's separate folder may have different sites or weights.
    requires_score_dir = False
    if score_dir:
        by_id = resolve_score_cache(pgs_id=manifest["pgs_id"], genome_build=normalized_build)
        requires_score_dir = by_id["status"] != "installed" or Path(by_id["score_dir"]).resolve() != directory.resolve()
    return {
        "status": "installed",
        "requires_score_dir": requires_score_dir,
        "score_dir": str(directory),
        "manifest": manifest,
        "variants_db": str(variants_db_path(directory)),
    }


def _score_cache_dir_for_id(pgs_id: str, genome_build: str) -> Path:
    requested_dir = library_manager.prs_scoring_file_dir(pgs_id, genome_build)
    if validate_score_cache(
        requested_dir,
        expected_pgs_id=pgs_id,
        expected_genome_build=genome_build,
    )["valid"]:
        return requested_dir

    score_root = requested_dir.parent
    valid_dirs: list[Path] = []
    if score_root.exists():
        for manifest in sorted(score_root.glob("*/manifest.json")):
            score_dir = manifest.parent
            if validate_score_cache(score_dir, expected_pgs_id=pgs_id)["valid"]:
                valid_dirs.append(score_dir)
    if len(valid_dirs) == 1:
        return valid_dirs[0]
    return requested_dir


def score_cache_status(
    *,
    pgs_id: str | None,
    genome_build: str,
    score_dir: str | Path | None = None,
) -> JsonObject:
    clean = pgs_catalog.normalize_pgs_id(pgs_id)
    normalized_build = normalize_build(genome_build)
    directory = Path(score_dir).expanduser() if score_dir else library_manager.prs_scoring_file_dir(clean or str(pgs_id or "unknown"), normalized_build)
    validation = validate_score_cache(
        directory,
        expected_pgs_id=clean or None,
        expected_genome_build=normalized_build if not score_dir or clean else None,
    )
    manifest = validation.get("manifest") if isinstance(validation.get("manifest"), dict) else read_manifest(directory)
    installed = bool(validation["valid"])
    score_id = clean or str(pgs_id or manifest.get("pgs_id") or "").strip()
    return library_manager.prs_scoring_file_status(
        score_id=score_id,
        genome_build=normalized_build,
        score_dir=directory,
        installed=installed,
        validation={key: value for key, value in validation.items() if key != "manifest"},
    )


def load_variants(score_dir: str | Path) -> list[JsonObject]:
    path = variants_db_path(score_dir)
    with connect_sqlite(path) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            select variant_index, variant_id, rsid, chrom, pos, effect_allele,
                   other_allele, effect_weight, harmonized, palindromic,
                   source_row_number
            from score_variants
            order by variant_index
            """
        ).fetchall()
    output = []
    for row in rows:
        output.append(
            {
                "variant_index": int(row["variant_index"]),
                "variant_id": row["variant_id"],
                "rsid": row["rsid"],
                "chrom": row["chrom"],
                "pos": int(row["pos"]),
                "effect_allele": row["effect_allele"],
                "other_allele": row["other_allele"],
                "effect_weight": float(row["effect_weight"]),
                "harmonized": bool(row["harmonized"]),
                "palindromic": bool(row["palindromic"]),
                "source_row_number": int(row["source_row_number"]),
            }
        )
    return output


def read_manifest(score_dir: str | Path) -> JsonObject:
    path = manifest_path(score_dir)
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def manifest_path(score_dir: str | Path) -> Path:
    return Path(score_dir) / MANIFEST_NAME


def variants_db_path(score_dir: str | Path) -> Path:
    return Path(score_dir) / VARIANTS_DB_NAME


def parse_scoring_file(path: str | Path) -> JsonObject:
    metadata: JsonObject = {}
    variants: list[JsonObject] = []
    skipped: dict[str, int] = {}
    header: list[str] | None = None
    delimiter = "\t"
    for line_number, raw_line in enumerate(_iter_text_lines(path), start=1):
        line = raw_line.rstrip("\n\r")
        if not line:
            continue
        if line.startswith("#"):
            _parse_metadata_line(line, metadata)
            continue
        if header is None:
            delimiter = "\t" if "\t" in line else " "
            header = _split_line(line, delimiter)
            model_columns = {
                i: name.strip().lower() for i, name in enumerate(header)
                if name.strip().lower() in _MODEL_FLAGS | _DOSAGE_WEIGHTS
            }
            continue
        row_values = _split_line(line, delimiter)
        if not header or len(row_values) < len(header):
            skipped["malformed_row"] = skipped.get("malformed_row", 0) + 1
            continue
        for i, name in model_columns.items():
            value = row_values[i].strip().lower()
            if value in {"", ".", "na", "nr"} or (name in _MODEL_FLAGS and value in {"false", "0"}):
                continue
            raise ValueError(f"Unsupported non-additive score field {name} on line {line_number}")
        row = dict(zip(header, row_values, strict=False))
        parsed = _variant_from_row(row, line_number=line_number)
        if parsed.get("status") != "usable":
            reason = str(parsed.get("reason") or "unusable")
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        variants.append(parsed["variant"])
    if header is None:
        raise ValueError(f"scoring file has no header row: {path}")
    accounting.source_term_count(len(variants), skipped, metadata)
    pgs_id = _metadata_value(metadata, "pgs_id", "PGS ID", "Polygenic Score (PGS) ID")
    return {
        "pgs_id": pgs_catalog.normalize_pgs_id(pgs_id),
        "metadata": metadata,
        "columns": header,
        "variants": variants,
        "variant_count": len(variants),
        "skipped": skipped,
        "harmonized": {"hm_chr", "hm_pos"} <= {column.strip().lower() for column in header},
    }


def write_variants_db(path: str | Path, variants: Iterable[JsonObject]) -> None:
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(prefix=f".{db_path.name}.", suffix=".tmp", dir=db_path.parent, delete=False)
    tmp_path = Path(handle.name)
    handle.close()
    try:
        with connect_sqlite(tmp_path) as connection:
            connection.executescript(
                """
                create table score_variants (
                  variant_index integer primary key,
                  variant_id text,
                  rsid text,
                  chrom text not null,
                  pos integer not null,
                  effect_allele text not null,
                  other_allele text,
                  effect_weight real not null,
                  harmonized integer not null,
                  palindromic integer not null,
                  source_row_number integer not null
                );
                create index score_variants_locus_idx on score_variants(chrom, pos);
                """
            )
            rows = []
            for index, variant in enumerate(variants):
                rows.append(
                    (
                        index,
                        variant.get("variant_id"),
                        variant.get("rsid"),
                        variant["chrom"],
                        int(variant["pos"]),
                        str(variant["effect_allele"]).upper(),
                        str(variant.get("other_allele") or "").upper() or None,
                        float(variant["effect_weight"]),
                        1 if variant.get("harmonized") else 0,
                        1 if variant.get("palindromic") else 0,
                        int(variant.get("source_row_number") or 0),
                    )
                )
            connection.executemany(
                """
                insert into score_variants(
                  variant_index, variant_id, rsid, chrom, pos, effect_allele,
                  other_allele, effect_weight, harmonized, palindromic,
                  source_row_number
                )
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        tmp_path.replace(db_path)
    finally:
        _unlink_if_exists(tmp_path)
        _unlink_if_exists(tmp_path.with_name(tmp_path.name + "-journal"))
        _unlink_if_exists(tmp_path.with_name(tmp_path.name + "-wal"))
        _unlink_if_exists(tmp_path.with_name(tmp_path.name + "-shm"))


def unsupported_genome_build_result(genome_build: str) -> JsonObject:
    normalized_build = normalize_build(genome_build)
    return {
        "status": "out_of_scope_for_input",
        "coverage_state": "out_of_scope_for_input",
        "genome_build": normalized_build,
        "supported_genome_builds": list(SUPPORTED_GENOME_BUILDS),
        "message": "PRS scoring-file workflows support GRCh37/hg19 and GRCh38/hg38 genome builds.",
        "source_urls": source_context.source_urls(),
        "limitations": source_context.limitations(),
        "next_actions": [
            {
                "action": "choose_supported_genome_build",
                "supported_genome_builds": list(SUPPORTED_GENOME_BUILDS),
            }
        ],
    }


def _requires_score_import(
    *,
    pgs_id: str | None,
    genome_build: str,
    score_dir: Path | None = None,
    requires_score_dir: bool = False,
) -> JsonObject:
    status = score_cache_status(pgs_id=pgs_id, genome_build=genome_build, score_dir=score_dir)
    normalized_build = str(status["genome_build"])
    score_id = str(status["library"]) if status.get("library") != "local_prs_score_cache" else str(pgs_id or "").strip()
    # A catalog import cannot repair a caller-owned directory or a custom ID.
    catalog_import = not requires_score_dir and pgs_catalog.is_catalog_id(score_id)
    missing_request = library_manager.prs_scoring_file_missing_request(
        score_id=score_id if catalog_import else None,
        genome_build=normalized_build,
        score_dir=score_dir,
        validation=status.get("validation") if isinstance(status.get("validation"), dict) else None,
    )
    status = missing_request["missing_library"]
    command = str(status.get("install_command") or "")
    next_actions: list[JsonObject] = []
    if catalog_import:
        next_actions.append(
            {
                "action": "import_scoring_file",
                "operation": "prs.import_scoring_file",
                "pgs_id": score_id,
                "genome_build": normalized_build,
                "install_command": command,
            }
        )
    elif requires_score_dir:
        next_actions.append({"action": "provide_valid_score_dir"})
    else:
        next_actions.append({"action": "choose_pgs_id_or_supply_score_dir"})
    result: JsonObject = {
        "status": "requires_score_import",
        "pgs_id": score_id or pgs_id,
        "genome_build": normalized_build,
        "score_dir": str(score_dir) if score_dir else None,
        "message": "Import the public or local scoring file before checking overlap or calculating a PRS.",
        "missing_library": status,
        "score_cache_status": status,
        "how_it_helps": status["helps"],
        "source_urls": source_context.source_urls(),
        "limitations": source_context.limitations(),
        "next_actions": next_actions,
    }
    if catalog_import:
        result["import_commands"] = [{
            "operation": "prs.import_scoring_file",
            "params": {"pgs_id": score_id, "genome_build": normalized_build},
            "command": command,
        }]
        result["ask_user"] = missing_request["ask_user"]
    return result


def import_scoring_file_command(pgs_id: str, genome_build: str) -> str:
    status = library_manager.prs_scoring_file_status(
        score_id=pgs_catalog.normalize_pgs_id(pgs_id) or str(pgs_id),
        genome_build=normalize_build(genome_build),
    )
    return str(status["install_command"])


def _variant_from_row(row: JsonObject, *, line_number: int) -> JsonObject:
    harmonized = any(key.strip().lower() in {"hm_chr", "hm_pos"} for key in row)
    if harmonized:
        chrom, pos = _first_value(row, "hm_chr"), _first_value(row, "hm_pos")
        if not chrom or not pos:
            return {"status": "skipped", "reason": "incomplete_harmonized_coordinates"}
    else:
        chrom = _first_value(row, "chr_name", "chromosome", "chrom", "chr")
        pos = _first_value(row, "chr_position", "position", "pos")
    effect_allele = _first_value(row, "effect_allele", "effect allele")
    other_allele = _first_value(row, "other_allele", "reference_allele", "non_effect_allele", "hm_inferOtherAllele")
    weight = _first_value(row, "effect_weight", "weight", "beta")
    if not chrom or not pos or not effect_allele or not weight:
        return {"status": "skipped", "reason": "missing_required_columns"}
    try:
        parsed_pos = int(str(pos).replace(",", ""))
        parsed_weight = float(str(weight))
    except ValueError:
        return {"status": "skipped", "reason": "invalid_position_or_weight"}
    if parsed_pos < 1 or not _normalize_chrom(chrom):
        return {"status": "skipped", "reason": "invalid_coordinates"}
    if not math.isfinite(parsed_weight):
        raise ValueError(f"Non-finite effect weight on line {line_number}")
    effect = _clean_allele(effect_allele)
    other = _clean_allele(other_allele)
    if not _is_supported_allele(effect) or (other and not _is_supported_allele(other)):
        return {"status": "skipped", "reason": "unsupported_allele"}
    rsid = _first_value(row, "hm_rsID", "rsID", "rsid", "rs_id")
    variant_id = _first_value(row, "hm_variant_id", "variant_id", "variantID") or rsid or f"{chrom}:{parsed_pos}:{effect}:{other}"
    return {
        "status": "usable",
        "variant": {
            "variant_id": str(variant_id),
            "rsid": str(rsid or ""),
            "chrom": _normalize_chrom(str(chrom)),
            "pos": parsed_pos,
            "effect_allele": effect,
            "other_allele": other,
            "effect_weight": parsed_weight,
            "harmonized": harmonized,
            "palindromic": _is_palindromic(effect, other),
            "source_row_number": line_number,
        },
    }


def _manifest(
    *,
    score_id: str,
    genome_build: str,
    requested_genome_build: str,
    score_dir: Path,
    source_file: Path,
    source_label: str,
    source_choice: JsonObject,
    parsed: JsonObject,
    rest_metadata: JsonObject,
) -> JsonObject:
    return {
        "pgs_id": score_id,
        "genome_build": genome_build,
        "requested_genome_build": requested_genome_build,
        "score_dir": str(score_dir),
        "source_file": str(source_file),
        "source": source_label,
        "source_choice": source_choice,
        "imported_at": datetime.now(timezone.utc).isoformat(),
        "variant_count": parsed["variant_count"],
        "weight_model": "additive_per_copy",
        "skipped": parsed["skipped"],
        "coordinate_basis": "harmonized_pair" if parsed["harmonized"] else "reported_pair",
        "scoring_file_metadata": parsed["metadata"],
        "pgs_catalog_metadata": pgs_catalog._score_summary(rest_metadata) if rest_metadata else {},
        "limitations": source_context.limitations(),
    }


def _cache_summary(score_dir: Path, manifest: JsonObject) -> JsonObject:
    return {
        "pgs_id": manifest.get("pgs_id"),
        "genome_build": manifest.get("genome_build"),
        "requested_genome_build": manifest.get("requested_genome_build"),
        "score_dir": str(score_dir),
        "manifest_path": str(manifest_path(score_dir)),
        "variants_db": str(variants_db_path(score_dir)),
        "variant_count": manifest.get("variant_count"),
        "harmonized": manifest["coordinate_basis"] == "harmonized_pair",
        "source": manifest.get("source"),
        "source_choice": manifest.get("source_choice"),
        "imported_at": manifest.get("imported_at"),
    }


def _already_imported(
    score_dir: Path,
    *,
    requested_genome_build: str | None = None,
) -> JsonObject:
    manifest = read_manifest(score_dir)
    result = {
        "status": "already_installed",
        "pgs_id": manifest.get("pgs_id"),
        "genome_build": manifest.get("genome_build"),
        "score_cache": _cache_summary(score_dir, manifest),
        "next_actions": [{"action": "select_approved_genome_to_check_score_overlap"}],
    }
    if requested_genome_build:
        result["requested_genome_build"] = requested_genome_build
    if manifest.get("source_choice"):
        result["source_choice"] = manifest["source_choice"]
    return result


def _copy_source(source: Path, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve(strict=False) != target.resolve(strict=False):
        shutil.copyfile(source, target)
    return target


def _download_source(url: str, target: Path) -> None:
    library_manager.download_prs_scoring_file(url, target, user_agent=USER_AGENT)


def _unlink_if_exists(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        return


def _source_filename_for(path: Path) -> str:
    name = path.name
    if name.endswith(".gz"):
        return name
    return f"{name}.cached"


def _iter_text_lines(path: str | Path):
    source = Path(path)
    opener = gzip.open if source.name.endswith(".gz") else open
    with opener(source, "rt", encoding="utf-8", errors="replace", newline="") as handle:
        yield from handle


def _split_line(line: str, delimiter: str) -> list[str]:
    if delimiter == "\t":
        return next(csv.reader([line], delimiter="\t"))
    return line.split()


def _parse_metadata_line(line: str, metadata: JsonObject) -> None:
    clean = line.lstrip("#").strip()
    if not clean or clean.startswith("#"):
        return
    if "=" in clean:
        key, value = clean.split("=", 1)
    elif ":" in clean:
        key, value = clean.split(":", 1)
    else:
        return
    key = key.strip().strip("#").strip().replace(" ", "_").lower()
    if key:
        if key == "variants_number" and key in metadata and metadata[key] != value.strip():
            raise ValueError("Conflicting scoring file declarations for variants_number.")
        if key in {"genome_build", "hmpos_build"} and key in metadata:
            if normalize_build(metadata[key]) != normalize_build(value):
                raise ValueError(f"Conflicting scoring file declarations for {key}.")
        metadata[key] = value.strip()


def _metadata_value(metadata: JsonObject, *keys: str) -> str:
    normalized = {str(key).strip().replace(" ", "_").lower(): value for key, value in metadata.items()}
    for key in keys:
        value = normalized.get(key.strip().replace(" ", "_").lower())
        if value not in (None, ""):
            return str(value)
    return ""


def _first_value(row: JsonObject, *names: str) -> str:
    by_lower = {str(key).strip().lower(): value for key, value in row.items()}
    for name in names:
        value = by_lower.get(name.strip().lower())
        if value not in (None, "", "NR", "NA"):
            return str(value).strip()
    return ""


def _clean_allele(value: object) -> str:
    return str(value or "").strip().upper()


def _is_supported_allele(value: str) -> bool:
    if not value or value in {".", "?", "NR"}:
        return False
    if any(char in value for char in "<>[]"):
        return False
    return all(base in {"A", "C", "G", "T", "I", "D"} for base in value)


def _is_palindromic(effect: str, other: str) -> bool:
    if len(effect) != 1 or len(other) != 1:
        return False
    return {effect, other} in ({"A", "T"}, {"C", "G"})


def _normalize_chrom(value: str) -> str:
    clean = value.strip()
    if clean.lower().startswith("chr"):
        return clean[3:]
    return clean


def _infer_pgs_id_from_name(path: Path) -> str:
    for part in [path.name, *path.parts]:
        clean = pgs_catalog.normalize_pgs_id(part[:9])
        if clean.startswith("PGS") and len(clean) == 9:
            return clean
    return ""


def _short_file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()[:12].upper()
