"""Reconcile logical intake counts with the observations physically retained in an AGI."""

from __future__ import annotations

import json
import sqlite3

from .record_kinds import (
    RECORD_KIND_ARRAY_CALL, RECORD_KIND_ARRAY_NO_CALL, RECORD_KIND_NO_CALL,
    RECORD_KIND_REFERENCE_BLOCK, RECORD_KIND_VARIANT_CALL,
)

_KINDS = {
    RECORD_KIND_ARRAY_CALL, RECORD_KIND_ARRAY_NO_CALL, RECORD_KIND_NO_CALL,
    RECORD_KIND_REFERENCE_BLOCK, RECORD_KIND_VARIANT_CALL,
}


def retained_counts_valid(db: sqlite3.Connection, state: dict | None = None, *, counts: dict | None = None) -> bool:
    """Compare counts by kind, allowing only declared omission or lossless reference coalescing."""
    if state is None:
        stats = {key: int(value) for key, value in db.execute("select key,value from stats")}
        row = db.execute("select value from metadata where key='include_reference'").fetchone()
        variants_only = bool(row and json.loads(row[0]) is False)
    else:
        stats = state["stats"]
        variants_only = state["metadata"].get("include_reference") is False
    if counts is None:
        counts = dict(db.execute("select record_kind,count(*) from records group by record_kind"))
    if counts.keys() - _KINDS:
        return False
    variants = counts.get(RECORD_KIND_VARIANT_CALL, 0)
    references = counts.get(RECORD_KIND_REFERENCE_BLOCK, 0)
    array_calls = counts.get(RECORD_KIND_ARRAY_CALL, 0)
    no_calls = counts.get(RECORD_KIND_NO_CALL, 0) + counts.get(RECORD_KIND_ARRAY_NO_CALL, 0)
    logical_references = stats.get("reference_records", -1)
    logical_no_calls = stats.get("no_call_records", -1)
    if (variants != stats.get("variant_records") or logical_no_calls < 0 or logical_references < 0
            or stats.get("total_records") != variants + array_calls + logical_references + logical_no_calls):
        return False
    # Variant-only VCF builds still count all input rows. A composite that
    # added other calls may since have recalculated stats from physical rows.
    if variants_only and not (references or array_calls or no_calls):
        return True
    if no_calls != logical_no_calls or references > logical_references:
        return False
    if references == logical_references:
        return True
    # Each coalesced reference run contains between one and its span in input
    # observations. No other record kind can shrink during coalescing.
    capacity = db.execute(
        "select coalesce(sum(end-pos+1),0) from records where record_kind=?", (RECORD_KIND_REFERENCE_BLOCK,)
    ).fetchone()[0]
    return logical_references <= capacity
