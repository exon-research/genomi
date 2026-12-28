"""Compact, snapshot-bound personal prediction store kept beside an Active Genome Index.

Each genome's materialized predictions live in its own work directory under
``predictions/<model>.sqlite`` (chmod ``PRIVATE_FILE_MODE``), completely outside
the immutable Active Genome Index SQLite. Rows are keyed by canonical integer
``(chrom_code, pos, allele_code)`` (never by SQLite ``rowid``) so predictions
survive public library removal and can be verified across portable transfers.
"""

from __future__ import annotations

from array import array
import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from ....active_genome_index.snv_observations import canonical_nuclear_chrom
from ....runtime.private_storage import PRIVATE_FILE_MODE
from ....runtime.sqlite_support import connect_readonly_sqlite, connect_sqlite
from . import prediction_storage
from .models import ALPHAGENOME_AVI, avi_model_declaration

JsonObject = dict[str, Any]

STORE_SCHEMA_VERSION = 2
PREDICTIONS_DIR_NAME = "predictions"

FLAG_IS_PASS = 1 << 0
FLAG_HAS_CONFLICT = 1 << 1

CHROM_TO_CODE: dict[str, int] = {
    **{f"chr{n}": n for n in range(1, 23)},
    "chrX": 23,
    "chrY": 24,
}
CODE_TO_CHROM: dict[int, str] = {code: chrom for chrom, code in CHROM_TO_CODE.items()}

_SNV_PAIRS: tuple[tuple[str, str], ...] = (
    ("A", "C"), ("A", "G"), ("A", "T"),
    ("C", "A"), ("C", "G"), ("C", "T"),
    ("G", "A"), ("G", "C"), ("G", "T"),
    ("T", "A"), ("T", "C"), ("T", "G"),
)
ALLELE_TO_CODE: dict[tuple[str, str], int] = {pair: idx for idx, pair in enumerate(_SNV_PAIRS)}
CODE_TO_ALLELE: dict[int, tuple[str, str]] = {idx: pair for idx, pair in enumerate(_SNV_PAIRS)}


def store_path(agi_work_dir: str | Path, model: str) -> Path:
    return Path(agi_work_dir) / PREDICTIONS_DIR_NAME / f"{model}.sqlite"


def pack_alleles_ipc(alleles: Iterable[tuple[int, str, str]]) -> bytes:
    """Pack ``(pos, ref, alt)`` SNV keys into a flat 64-bit integer buffer for fast worker IPC."""
    buf = array("Q")
    for pos, ref, alt in alleles:
        code = ALLELE_TO_CODE.get((ref, alt))
        if code is not None:
            buf.append((int(pos) << 4) | code)
    return buf.tobytes()


def unpack_alleles_ipc(payload: bytes) -> set[tuple[int, str, str]]:
    """Restore ``(pos, ref, alt)`` SNV keys from a packed 64-bit integer buffer."""
    buf = array("Q")
    buf.frombytes(payload)
    out: set[tuple[int, str, str]] = set()
    for packed in buf:
        pos = int(packed >> 4)
        ref, alt = CODE_TO_ALLELE[int(packed & 0xF)]
        out.add((pos, ref, alt))
    return out


def encode_flags(*, is_pass: bool, has_conflict: bool) -> int:
    flags = 0
    if is_pass:
        flags |= FLAG_IS_PASS
    if has_conflict:
        flags |= FLAG_HAS_CONFLICT
    return flags


def decode_flags(flags: int) -> tuple[bool, bool]:
    return bool(flags & FLAG_IS_PASS), bool(flags & FLAG_HAS_CONFLICT)


def open_writable(path: Path, *, bulk_mode: bool = False) -> sqlite3.Connection:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    connection = connect_sqlite(path, create_parent=True)
    if bulk_mode:
        connection.execute("pragma journal_mode = wal")
        connection.execute("pragma synchronous = normal")
        connection.execute("pragma cache_size = -65536")
        connection.execute("pragma temp_store = memory")
    try:
        os.chmod(path, PRIVATE_FILE_MODE)
        connection.execute("begin immediate")
        connection.execute("create table if not exists metadata (key text primary key, value text not null)")
        repacked = prediction_storage.ensure_table(connection)
        if repacked or not bulk_mode:
            ensure_query_indexes(connection)
        connection.commit()
        if repacked:
            connection.execute("vacuum")
    except BaseException:
        connection.close()  # roll back the entire unverified rewrite
        raise
    return connection


def drop_query_indexes(connection: sqlite3.Connection) -> None:
    connection.execute("drop index if exists idx_allele_predictions_phred_high")


def ensure_query_indexes(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        create index if not exists idx_allele_predictions_phred_high
            on allele_predictions(phred desc, raw_score desc, chrom_code, pos, allele_code)
            where phred >= 10.0
        """
    )


def open_readonly(path: Path) -> sqlite3.Connection:
    connection = connect_readonly_sqlite(path)
    connection.execute("pragma cache_size = -32768")
    return connection


def compact_if_needed(path: Path, *, expected_count: int) -> None:
    """A repeated match can repack a complete store without downloading the source."""
    with open_readonly(path) as connection:
        columns = {row[1] for row in connection.execute("pragma table_info(allele_predictions)")}
        if not columns or connection.execute("select count(*) from allele_predictions").fetchone()[0] != expected_count:
            raise ValueError("Incomplete personal prediction store. Rebuild with the public library and force=true.")
        if "raw_value" in columns:
            return
    # Leave room for the transactional rewrite, WAL and VACUUM. Queries
    # remain available in place on a nearly full volume.
    if shutil.disk_usage(path.parent).free > 4 * path.stat().st_size + 64 * 1024**2:
        with open_writable(path):
            pass


def read_metadata(path: Path) -> JsonObject | None:
    if not path.is_file():
        return None
    try:
        with open_readonly(path) as connection:
            if not connection.execute(
                "select 1 from sqlite_master where type='table' and name='metadata'"
            ).fetchone():
                return None
            rows = connection.execute("select key, value from metadata").fetchall()
    except sqlite3.DatabaseError:
        return None
    result: JsonObject = {}
    for row in rows:
        try:
            result[str(row["key"])] = json.loads(str(row["value"]))
        except json.JSONDecodeError:
            result[str(row["key"])] = row["value"]
    return result


def current_calls(metadata: JsonObject) -> bool:
    """Only whole-call evidence supports joint quality filters and sample-level display."""
    return metadata.get("schema_version") == STORE_SCHEMA_VERSION


def observation_status(metadata: JsonObject) -> str:
    """Completed scores can still need their observations rebuilt from the approved index."""
    status = metadata.get("materialization_status") or "not_materialized"
    return "not_materialized" if status == "completed" and not current_calls(metadata) else status


def local_refresh_scope(metadata: JsonObject | None) -> JsonObject | None:
    """Match arguments that recover previously merged observations without a new download."""
    if not metadata or metadata.get("materialization_status") != "completed" or metadata.get("schema_version") != 1:
        return None
    if metadata.get("scope") == "whole_genome":
        return {}
    if metadata.get("scope") == "partial_chromosomes" and metadata.get("requested_chromosomes"):
        return {"chromosomes": metadata["requested_chromosomes"]}
    return None


def verified_whole_genome_match(path: Path, metadata: JsonObject, result: JsonObject) -> bool:
    """Read back the committed private store before releasing the public source."""
    if (metadata.get("materialization_status") != "completed" or metadata.get("scope") != "whole_genome"
            or not result["score_summary"]["matched_count"]
            or any(metadata.get(key) != result[key] for key in (
                "agi_snapshot_id", "library_version", "materialized_at_utc", "score_summary", "coverage_audit",
            ))):
        return False
    try:
        with open_readonly(path) as connection:
            return compute_score_summary(connection) == result["score_summary"]
    except sqlite3.DatabaseError:
        return False


def inventory_for_work_dir(
    agi_work_dir: str | Path,
    *,
    agi_snapshot_id: str | None = None,
    agi_origin_snapshot_id: str | None = None,
) -> dict[str, JsonObject]:
    """Compact inventory of personal prediction stores under an approved AGI's work directory."""
    pred_dir = Path(agi_work_dir) / PREDICTIONS_DIR_NAME
    if not pred_dir.is_dir():
        return {}
    inventory: dict[str, JsonObject] = {}
    for candidate in sorted(pred_dir.glob("*.sqlite")):
        meta = read_metadata(candidate)
        if not meta or not meta.get("model"):
            continue
        model = str(meta["model"])
        binding = verify_store_binding(
            meta,
            agi_snapshot_id=agi_snapshot_id,
            agi_origin_snapshot_id=agi_origin_snapshot_id,
        )
        summary = meta.get("score_summary") or {}
        inventory[model] = {
            "status": observation_status(meta),
            "binding": binding,
            "library": meta.get("library"),
            "library_version": meta.get("library_version"),
            "scope": meta.get("scope"),
            **({"matched_chromosomes": meta["requested_chromosomes"]}
               if meta.get("materialization_status") == "completed" and meta.get("requested_chromosomes") else {}),
            "matched_count": int(summary.get("matched_count") or 0),
            "count_phred_ge_20": int(summary.get("count_phred_ge_20") or 0),
            "count_phred_ge_30": int(summary.get("count_phred_ge_30") or 0),
            "storage_bytes": candidate.stat().st_size,
            "materialized_at_utc": meta.get("materialized_at_utc"),
        }
    return inventory


def write_metadata(connection: sqlite3.Connection, values: JsonObject) -> None:
    connection.executemany(
        "insert or replace into metadata(key, value) values (?, ?)",
        [(key, json.dumps(val, sort_keys=True)) for key, val in values.items()],
    )


def reset_predictions(connection: sqlite3.Connection) -> None:
    connection.execute("delete from metadata")
    connection.execute("delete from allele_predictions")


def replace_chromosome_predictions(
    connection: sqlite3.Connection,
    chrom: str,
    rows: Iterable[tuple[int, int, int, float, float, int, int | None, int | None, str | None, str | None, int, str | None, str | None]],
) -> int:
    chrom_code = CHROM_TO_CODE[chrom]
    connection.execute("delete from allele_predictions where chrom_code = ?", (chrom_code,))
    batch = list(rows)
    if batch:
        connection.executemany(prediction_storage.INSERT_ROW, batch)
    return len(batch)


def compute_score_summary(connection: sqlite3.Connection) -> JsonObject:
    row = connection.execute(
        """
        select
            count(*) as matched_count,
            coalesce(sum(case when (flags & 1) = 1 then 1 else 0 end), 0) as passing_matched_count,
            coalesce(sum(case when phred >= 10.0 then 1 else 0 end), 0) as count_phred_ge_10,
            coalesce(sum(case when phred >= 15.0 then 1 else 0 end), 0) as count_phred_ge_15,
            coalesce(sum(case when phred >= 20.0 then 1 else 0 end), 0) as count_phred_ge_20,
            coalesce(sum(case when phred >= 30.0 then 1 else 0 end), 0) as count_phred_ge_30,
            max(phred) as max_phred,
            max(raw_score) as max_raw_score
        from allele_predictions
        """
    ).fetchone()
    if row is None:
        return {
            "matched_count": 0,
            "passing_matched_count": 0,
            "count_phred_ge_10": 0,
            "count_phred_ge_15": 0,
            "count_phred_ge_20": 0,
            "count_phred_ge_30": 0,
            "max_phred": None,
            "max_raw_score": None,
        }
    return {
        "matched_count": int(row["matched_count"]),
        "passing_matched_count": int(row["passing_matched_count"]),
        "count_phred_ge_10": int(row["count_phred_ge_10"]),
        "count_phred_ge_15": int(row["count_phred_ge_15"]),
        "count_phred_ge_20": int(row["count_phred_ge_20"]),
        "count_phred_ge_30": int(row["count_phred_ge_30"]),
        "max_phred": round(float(row["max_phred"]), 4) if row["max_phred"] is not None else None,
        "max_raw_score": round(float(row["max_raw_score"]), 4) if row["max_raw_score"] is not None else None,
    }


def verify_store_binding(
    metadata: JsonObject,
    *,
    agi_snapshot_id: str | None,
    agi_origin_snapshot_id: str | None = None,
) -> str:
    """Verify that a personal prediction store belongs to the approved AGI snapshot."""
    stored_snapshot = str(metadata.get("agi_snapshot_id") or "").strip()
    stored_origin = str(metadata.get("agi_origin_snapshot_id") or "").strip()
    current_snapshot = str(agi_snapshot_id or "").strip()
    current_origin = str(agi_origin_snapshot_id or "").strip()

    if not current_snapshot or not stored_snapshot:
        return "snapshot_unverified"
    if stored_snapshot == current_snapshot:
        return "exact_snapshot_matched"
    if current_origin and current_origin in {stored_snapshot, stored_origin}:
        return "origin_snapshot_matched"
    if stored_origin and stored_origin == current_snapshot:
        return "origin_snapshot_matched"
    return "snapshot_mismatch"


def read_high_impact_predictions(
    path: Path,
    *,
    min_phred: float,
) -> dict[str, JsonObject]:
    """Read all personal predictions at or above ``min_phred`` keyed by ``chr:pos:ref>alt``."""
    with open_readonly(path) as connection:
        rows = connection.execute(
            """
            select chrom_code, pos, allele_code, raw_score, phred,
                   flags, depth, genotype_quality, genotype, filter, genotype_filter, observation_count
            from allele_predictions
            where phred >= ?
            order by phred desc, raw_score desc, chrom_code asc, pos asc, allele_code asc
            """,
            (float(min_phred),),
        ).fetchall()
    result: dict[str, JsonObject] = {}
    for row in rows:
        chrom = CODE_TO_CHROM[int(row["chrom_code"])]
        ref, alt = CODE_TO_ALLELE[int(row["allele_code"])]
        is_pass, has_conflict = decode_flags(int(row["flags"]))
        pos = int(row["pos"])
        key = f"{chrom}:{pos}:{ref}>{alt}"
        result[key] = {
            "chrom": chrom,
            "pos": pos,
            "ref": ref,
            "alt": alt,
            "raw_score": round(float(row["raw_score"]), 6),
            "phred": round(float(row["phred"]), 4),
            "is_pass": is_pass,
            "has_conflict": has_conflict,
            "depth": row["depth"],
            "genotype_quality": row["genotype_quality"],
            "genotype": row["genotype"],
            "filter": row["filter"],
            **({"genotype_filter": row["genotype_filter"]} if row["genotype_filter"] is not None else {}),
            "observation_count": int(row["observation_count"]),
        }
    return result


def lookup_allele_prediction(
    agi_work_dir: str | Path,
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    *,
    agi_snapshot_id: str | None = None,
    agi_origin_snapshot_id: str | None = None,
    model: str = ALPHAGENOME_AVI,
) -> JsonObject | None:
    """Sub-millisecond primary-key lookup of one exact allele in a genome's personal prediction store."""
    canonical = canonical_nuclear_chrom(chrom)
    ref_u = str(ref or "").strip().upper()
    alt_u = str(alt or "").strip().upper()
    if not canonical or (ref_u, alt_u) not in ALLELE_TO_CODE:
        return None
    path = store_path(agi_work_dir, model)
    meta = read_metadata(path)
    if not meta or meta.get("materialization_status") != "completed" or not current_calls(meta):
        return None
    binding = verify_store_binding(
        meta,
        agi_snapshot_id=agi_snapshot_id,
        agi_origin_snapshot_id=agi_origin_snapshot_id,
    )
    if binding not in {"exact_snapshot_matched", "origin_snapshot_matched"}:
        return None

    chrom_code = CHROM_TO_CODE[canonical]
    allele_code = ALLELE_TO_CODE[(ref_u, alt_u)]
    with open_readonly(path) as connection:
        row = connection.execute(
            """
            select raw_score, phred, flags, depth, genotype_quality, genotype, filter, genotype_filter, observation_count
            from allele_predictions
            where chrom_code = ? and pos = ? and allele_code = ?
            """,
            (chrom_code, int(pos), allele_code),
        ).fetchone()
    if row is None:
        return None

    phred = round(float(row["phred"]), 4)
    raw_score = round(float(row["raw_score"]), 6)
    is_pass, has_conflict = decode_flags(int(row["flags"]))
    decl = avi_model_declaration(version=meta.get("library_version"))
    return {
        "model": model,
        "library": meta.get("library"),
        "library_version": meta.get("library_version"),
        "snapshot_binding": binding,
        "chrom": canonical,
        "pos": int(pos),
        "ref": ref_u,
        "alt": alt_u,
        "raw_score": raw_score,
        "phred": phred,
        "genome_wide_top_fraction_approx": round(10.0 ** (-phred / 10.0), 8),
        "observation": {
            "genotype": row["genotype"],
            "filter": row["filter"],
            **({"genotype_filter": row["genotype_filter"]} if row["genotype_filter"] is not None else {}),
            "is_pass": is_pass,
            "depth": row["depth"],
            "genotype_quality": row["genotype_quality"],
            "observation_count": int(row["observation_count"]),
            "has_conflict": has_conflict,
        },
        "evidence_dependencies": decl["evidence_dependencies"],
    }


def lookup_position_predictions(
    agi_work_dir: str | Path,
    positions: Iterable[tuple[str, int]],
    *,
    agi_snapshot_id: str | None = None,
    agi_origin_snapshot_id: str | None = None,
    model: str = ALPHAGENOME_AVI,
) -> JsonObject | None:
    """Fast primary-key prefix lookup of carried SNV predictions at one or more ``(chrom, pos)`` sites."""
    normalized: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for chrom, pos in positions:
        canonical = canonical_nuclear_chrom(chrom)
        if not canonical or pos is None:
            continue
        key = (CHROM_TO_CODE[canonical], int(pos))
        if key not in seen:
            seen.add(key)
            normalized.append(key)
    if not normalized:
        return None

    path = store_path(agi_work_dir, model)
    meta = read_metadata(path)
    if not meta or meta.get("materialization_status") != "completed" or not current_calls(meta):
        return None
    binding = verify_store_binding(
        meta,
        agi_snapshot_id=agi_snapshot_id,
        agi_origin_snapshot_id=agi_origin_snapshot_id,
    )
    if binding not in {"exact_snapshot_matched", "origin_snapshot_matched"}:
        return None

    records: list[JsonObject] = []
    with open_readonly(path) as connection:
        for chrom_code, pos in normalized:
            rows = connection.execute(
                """
                select chrom_code, pos, allele_code, raw_score, phred,
                       flags, depth, genotype_quality, genotype, filter, genotype_filter, observation_count
                from allele_predictions
                where chrom_code = ? and pos = ?
                order by phred desc, raw_score desc, allele_code asc
                """,
                (chrom_code, pos),
            ).fetchall()
            for row in rows:
                ref, alt = CODE_TO_ALLELE[int(row["allele_code"])]
                phred = round(float(row["phred"]), 4)
                raw_score = round(float(row["raw_score"]), 6)
                is_pass, has_conflict = decode_flags(int(row["flags"]))
                records.append(
                    {
                        "chrom": CODE_TO_CHROM[int(row["chrom_code"])],
                        "pos": int(row["pos"]),
                        "ref": ref,
                        "alt": alt,
                        "raw_score": raw_score,
                        "phred": phred,
                        "genome_wide_top_fraction_approx": round(10.0 ** (-phred / 10.0), 8),
                        "observation": {
                            "genotype": row["genotype"],
                            "filter": row["filter"],
                            **({"genotype_filter": row["genotype_filter"]} if row["genotype_filter"] is not None else {}),
                            "is_pass": is_pass,
                            "depth": row["depth"],
                            "genotype_quality": row["genotype_quality"],
                            "observation_count": int(row["observation_count"]),
                            "has_conflict": has_conflict,
                        },
                    }
                )
    if not records:
        return None
    decl = avi_model_declaration(version=meta.get("library_version"))
    return {
        "model": model,
        "library": meta.get("library"),
        "library_version": meta.get("library_version"),
        "snapshot_binding": binding,
        "evidence_dependencies": decl["evidence_dependencies"],
        "records": records,
    }
