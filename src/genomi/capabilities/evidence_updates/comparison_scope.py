"""Check that two readings describe comparable releases and variation identities."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ...coordinates import chromosome_key
from ..clinvar.carried_classifications import release_date
from .conditions import changed_conditions

JsonObject = dict[str, Any]


def comparison_gap(
    snapshot: JsonObject,
    previous: dict[str, JsonObject],
    reading: JsonObject,
    agi_snapshot_id: str | None,
) -> str | None:
    then, now = (
        release_date(snapshot["library_version"]),
        release_date(reading["library_version"]),
    )
    if snapshot["library"] != reading["library"] or not then or not now:
        return "incomparable_library_versions"
    if now < then:
        return "library_older_than_snapshot"
    current = reading["classifications"]
    for key in previous.keys() & current.keys():
        a, b = previous[key], current[key]
        # Older snapshots may store M even when today's normalized call uses MT.
        if chromosome_key(a.get("chrom") or "") != chromosome_key(b.get("chrom") or "") or any(
            a.get(field) != b.get(field) for field in ("pos", "ref", "alt")
        ):
            return "variation_identity_mismatch"
        if (
            a.get("allele_id")
            and b.get("allele_id")
            and a["allele_id"] != b["allele_id"]
        ):
            return "variation_identity_mismatch"
        if now == then and (
            changed_conditions(a, b)
            or any(a.get(k) != b.get(k) for k in ("clinical_significance", "review_status", "genes"))
        ):
            return "release_content_mismatch"
    if (
        now == then
        and snapshot.get("agi_snapshot_id") == agi_snapshot_id
        and previous.keys() != current.keys()
    ):
        return "release_content_mismatch"
    return None


def page_position(
    cursor: str | None,
    *,
    snapshot_id: str,
    agi_snapshot_id: str | None,
    reading: JsonObject,
    limit: int,
    thresholds: dict[str, int],
) -> tuple[int, str]:
    """Bind a continuation to the baseline, sample, page width and actual current evidence."""
    digest = hashlib.sha256()
    for value in (
        snapshot_id,
        agi_snapshot_id,
        limit,
        sorted(thresholds.items()),
        reading["library"],
        reading["library_version"],
    ):
        digest.update(json.dumps(value).encode())
    rows = reading["classifications"]
    for key in sorted(rows):
        digest.update(
            json.dumps(rows[key], sort_keys=True, separators=(",", ":")).encode()
        )
    prefix = digest.hexdigest()[:24]
    offset = 0
    if cursor:
        token, _, position = cursor.partition(".")
        if token != prefix or not position.isdecimal() or int(position) < 1:
            raise ValueError(
                "Invalid change cursor for this snapshot, sample, release, quality thresholds or page size."
            )
        offset = int(position)
        if offset % limit:
            raise ValueError("Invalid change page boundary.")
    return offset, f"{prefix}.{offset + limit}"
