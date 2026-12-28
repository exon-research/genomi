"""Compare two releases of a genome's materialized AlphaGenome AVI predictions."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ...active_genome_index.reader import ActiveGenomeIndexReader
from ..variant.effect_prediction import personal_store
from ..variant.effect_prediction.models import ALPHAGENOME_AVI, ALPHAGENOME_AVI_LIBRARY
from .sample_support import attach_current_support_for_rows, call_thresholds

JsonObject = dict[str, Any]

SNAPSHOT_META_KEY = "__prediction_snapshot_meta__"
DEFAULT_SNAPSHOT_PHRED_THRESHOLD = 20.0
SIGNIFICANT_PHRED_DELTA = 2.0
SIGNIFICANT_RAW_DELTA = 0.25

NEWLY_ABOVE_THRESHOLD = "newly_above_threshold"
SCORE_CHANGED = "score_changed"
DROPPED_BELOW_THRESHOLD = "dropped_below_threshold"
NO_LONGER_COVERED = "no_longer_covered"

PREDICTION_CHANGE_KINDS = (
    NEWLY_ABOVE_THRESHOLD,
    SCORE_CHANGED,
    DROPPED_BELOW_THRESHOLD,
    NO_LONGER_COVERED,
)
COMPARED_PREDICTION_FIELDS = ("phred", "raw_score", "coverage")


def read_current_avi_reading(
    reader: ActiveGenomeIndexReader,
    *,
    agi_work_dir: str | Path,
    phred_threshold: float = DEFAULT_SNAPSHOT_PHRED_THRESHOLD,
) -> JsonObject:
    """Read the approved genome's materialized personal AVI store for snapshotting or comparison."""
    store_file = personal_store.store_path(agi_work_dir, ALPHAGENOME_AVI)
    metadata = personal_store.read_metadata(store_file)
    if not metadata or metadata.get("materialization_status") != "completed":
        return {
            "status": "not_materialized",
            "materialization_status": personal_store.observation_status(metadata or {}),
        }

    binding = personal_store.verify_store_binding(
        metadata,
        agi_snapshot_id=reader.verified_snapshot_id,
        agi_origin_snapshot_id=reader.agi_origin_snapshot_id(),
    )
    if binding not in {"exact_snapshot_matched", "origin_snapshot_matched"}:
        return {
            "status": "source_unavailable",
            "reason": "personal_prediction_store_snapshot_mismatch",
            "library": ALPHAGENOME_AVI_LIBRARY,
            "library_version": str(metadata.get("library_version") or "unknown"),
        }

    if not personal_store.current_calls(metadata):
        return {
            "status": "not_materialized",
            "materialization_status": personal_store.observation_status(metadata),
            "refresh_scope": personal_store.local_refresh_scope(metadata),
        }

    alleles = personal_store.read_high_impact_predictions(store_file, min_phred=phred_threshold)
    meta_record: JsonObject = {
        "source_fingerprint": metadata.get("source_fingerprint"),
        "phred_threshold": float(phred_threshold),
        "scope": metadata.get("scope"),
        "requested_chromosomes": sorted(metadata.get("requested_chromosomes") or []),
        "score_summary": metadata.get("score_summary") or {},
        "coverage_audit": metadata.get("coverage_audit") or {},
        "agi_origin_snapshot_id": metadata.get("agi_origin_snapshot_id"),
        "genome_build": metadata.get("genome_build") or "GRCh38",
    }
    return {
        "library": str(metadata.get("library") or ALPHAGENOME_AVI_LIBRARY),
        "library_version": str(metadata.get("library_version") or ""),
        "library_retrieved_at": metadata.get("library_retrieved_at"),
        "source_fingerprint": metadata.get("source_fingerprint"),
        "store_file": store_file,
        "snapshot_binding": binding,
        "meta": meta_record,
        "findings": {SNAPSHOT_META_KEY: meta_record, **alleles},
        "alleles": alleles,
    }


def split_snapshot_findings(raw_findings: dict[str, JsonObject]) -> tuple[JsonObject, dict[str, JsonObject]]:
    meta = dict(raw_findings.get(SNAPSHOT_META_KEY) or {})
    alleles = {key: value for key, value in raw_findings.items() if key != SNAPSHOT_META_KEY}
    return meta, alleles


def score_tier_counts(alleles: dict[str, JsonObject]) -> dict[str, int]:
    """Bucket high-impact alleles into interpretable PHRED tiers."""
    ge_30 = sum(1 for item in alleles.values() if float(item.get("phred", 0.0)) >= 30.0)
    ge_25 = sum(1 for item in alleles.values() if 25.0 <= float(item.get("phred", 0.0)) < 30.0)
    ge_20 = sum(1 for item in alleles.values() if 20.0 <= float(item.get("phred", 0.0)) < 25.0)
    below_20 = sum(1 for item in alleles.values() if float(item.get("phred", 0.0)) < 20.0)
    counts = {
        "phred_ge_30": ge_30,
        "phred_25_to_30": ge_25,
        "phred_20_to_25": ge_20,
        "phred_lt_20": below_20,
    }
    return {key: val for key, val in counts.items() if val > 0}


def compare_prediction_readings(
    reader: ActiveGenomeIndexReader,
    *,
    earlier_meta: JsonObject,
    earlier_alleles: dict[str, JsonObject],
    current_reading: JsonObject,
    limit: int,
    offset: int = 0,
) -> JsonObject:
    """Compare baseline and current AVI high-impact alleles, distinguishing score shift from coverage loss."""
    current_alleles: dict[str, JsonObject] = current_reading["alleles"]
    store_file: Path = current_reading["store_file"]

    changes: dict[str, list[JsonObject]] = {kind: [] for kind in PREDICTION_CHANGE_KINDS}
    unchanged = 0

    for key, now in current_alleles.items():
        before = earlier_alleles.get(key)
        if before is None:
            changes[NEWLY_ABOVE_THRESHOLD].append(
                _change_row(now, before=None, to=now)
            )
            continue
        phred_delta = round(float(now["phred"]) - float(before["phred"]), 4)
        raw_delta = round(float(now["raw_score"]) - float(before["raw_score"]), 6)
        if abs(phred_delta) >= SIGNIFICANT_PHRED_DELTA or abs(raw_delta) >= SIGNIFICANT_RAW_DELTA:
            changes[SCORE_CHANGED].append(
                _change_row(now, before=before, to=now, phred_delta=phred_delta, raw_delta=raw_delta)
            )
        else:
            unchanged += 1

    # Inspect alleles present in baseline but absent above threshold in current reading.
    missing_from_high = [
        (key, before) for key, before in earlier_alleles.items() if key not in current_alleles
    ]
    current_lookup = _lookup_alleles_in_store(store_file, [before for _k, before in missing_from_high])
    for key, before in missing_from_high:
        now_lower = current_lookup.get(key)
        if now_lower is not None:
            phred_delta = round(float(now_lower["phred"]) - float(before["phred"]), 4)
            raw_delta = round(float(now_lower["raw_score"]) - float(before["raw_score"]), 6)
            changes[DROPPED_BELOW_THRESHOLD].append(
                _change_row(before, before=before, to=now_lower, phred_delta=phred_delta, raw_delta=raw_delta)
            )
        else:
            changes[NO_LONGER_COVERED].append(_change_row(before, before=before, to=None))

    if offset and not any(len(rows) > offset for rows in changes.values()):
        raise ValueError("Change cursor exceeds available results.")

    result: JsonObject = {
        "change_counts": {**{kind: len(rows) for kind, rows in changes.items()}, "unchanged": unchanged},
        "calibration_summary": _calibration_summary(
            earlier_meta.get("score_summary") or {},
            (current_reading.get("meta") or {}).get("score_summary") or {},
        ),
        "truncated_change_lists": [kind for kind, rows in changes.items() if len(rows) > offset + limit],
    }

    for kind, rows in changes.items():
        result[kind] = sorted(rows, key=_row_order)[offset : offset + limit]

    # Attach live sample call support to currently observed displayed rows.
    displayed_current = [
        row
        for kind in (NEWLY_ABOVE_THRESHOLD, SCORE_CHANGED, DROPPED_BELOW_THRESHOLD)
        for row in result[kind]
    ]
    thresholds = attach_current_support_for_rows(reader, displayed_current)
    result["current_call_thresholds"] = thresholds
    return result


def prediction_page_position(
    cursor: str | None,
    *,
    snapshot_id: str,
    agi_snapshot_id: str | None,
    reading: JsonObject,
    limit: int,
) -> tuple[int, str]:
    digest = hashlib.sha256()
    for value in (
        snapshot_id,
        agi_snapshot_id,
        limit,
        sorted(call_thresholds().items()),
        reading["library"],
        reading["library_version"],
        reading.get("source_fingerprint"),
        reading["meta"]["scope"],
        reading["meta"]["requested_chromosomes"],
    ):
        digest.update(json.dumps(value, sort_keys=True).encode("utf-8"))
    prefix = digest.hexdigest()[:24]
    offset = 0
    if cursor:
        token, _, position = cursor.partition(".")
        if token != prefix or not position.isdecimal() or int(position) < 1:
            raise ValueError("Invalid change cursor for this snapshot, sample, release or page size.")
        offset = int(position)
        if offset % limit:
            raise ValueError("Invalid change page boundary.")
    return offset, f"{prefix}.{offset + limit}"


def _lookup_alleles_in_store(store_file: Path, alleles: list[JsonObject]) -> dict[str, JsonObject]:
    if not alleles or not store_file.is_file():
        return {}
    found: dict[str, JsonObject] = {}
    with personal_store.open_readonly(store_file) as connection:
        for item in alleles:
            chrom = str(item["chrom"])
            chrom_code = personal_store.CHROM_TO_CODE.get(chrom)
            allele_code = personal_store.ALLELE_TO_CODE.get((str(item["ref"]), str(item["alt"])))
            if chrom_code is None or allele_code is None:
                continue
            pos = int(item["pos"])
            row = connection.execute(
                """
                select raw_score, phred
                from allele_predictions
                where chrom_code = ? and pos = ? and allele_code = ?
                """,
                (chrom_code, pos, allele_code),
            ).fetchone()
            if row is not None:
                key = f"{chrom}:{pos}:{item['ref']}>{item['alt']}"
                found[key] = {
                    **item,
                    "raw_score": round(float(row["raw_score"]), 6),
                    "phred": round(float(row["phred"]), 4),
                }
    return found


def _calibration_summary(earlier: JsonObject, current: JsonObject) -> JsonObject:
    fields = (
        "matched_count",
        "count_phred_ge_10",
        "count_phred_ge_15",
        "count_phred_ge_20",
        "count_phred_ge_30",
    )
    deltas = {
        f"{field}_delta": int(current.get(field) or 0) - int(earlier.get(field) or 0)
        for field in fields
    }
    prev_matched = int(earlier.get("matched_count") or 0)
    prev_20 = int(earlier.get("count_phred_ge_20") or 0)
    shifted = (
        (prev_matched > 0 and abs(deltas["matched_count_delta"]) / prev_matched > 0.05)
        or (prev_20 > 0 and abs(deltas["count_phred_ge_20_delta"]) / prev_20 > 0.10)
    )
    return {
        "earlier": {field: int(earlier.get(field) or 0) for field in fields},
        "current": {field: int(current.get(field) or 0) for field in fields},
        "deltas": deltas,
        "global_distribution_shifted": shifted,
    }


def _change_row(
    identity: JsonObject,
    *,
    before: JsonObject | None,
    to: JsonObject | None,
    phred_delta: float | None = None,
    raw_delta: float | None = None,
) -> JsonObject:
    row: JsonObject = {
        "chrom": identity["chrom"],
        "pos": int(identity["pos"]),
        "ref": identity["ref"],
        "alt": identity["alt"],
    }
    if before is not None:
        row["from"] = {"phred": float(before["phred"]), "raw_score": float(before["raw_score"])}
    if to is not None:
        row["to"] = {"phred": float(to["phred"]), "raw_score": float(to["raw_score"])}
    if phred_delta is not None:
        row["phred_delta"] = phred_delta
    if raw_delta is not None:
        row["raw_score_delta"] = raw_delta
    return row


def _row_order(row: JsonObject) -> tuple[float, float, str, int, str, str]:
    delta = abs(float(row.get("phred_delta") or 0.0))
    score = float((row.get("to") or row.get("from") or {}).get("phred") or 0.0)
    return (-delta, -score, str(row["chrom"]), int(row["pos"]), str(row["ref"]), str(row["alt"]))
