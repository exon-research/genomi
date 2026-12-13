"""Reference coverage on closed intervals, excluding overlapping no-calls."""

from __future__ import annotations

from typing import Any

from .record_kinds import RECORD_KIND_NO_CALL


def reference_segments(
    segments: list[tuple[int, int]],
    records: list[dict[str, Any]],
) -> list[tuple[int, int]]:
    gaps = _merge_segments(
        [
            (int(row["pos"]), int(row["end"]))
            for row in records
            if row.get("record_kind") == RECORD_KIND_NO_CALL
        ]
    )
    return _subtract_gaps(_merge_segments(segments), gaps)


def _subtract_gaps(
    segments: list[tuple[int, int]],
    gaps: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    """Subtract sorted, disjoint closed intervals without expanding to bases."""
    result = []
    i = 0
    for left, right in segments:
        while i < len(gaps) and gaps[i][0] <= right:
            start, end = gaps[i]
            if left < start:
                result.append((left, start - 1))
            left = max(left, end + 1)
            if end > right:
                break
            i += 1
        if left <= right:
            result.append((left, right))
    return result


def _merge_segments(segments: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not segments:
        return []
    ordered = sorted(segments)
    merged = [ordered[0]]
    for left, right in ordered[1:]:
        last_left, last_right = merged[-1]
        if left <= last_right + 1:
            merged[-1] = (last_left, max(last_right, right))
        else:
            merged.append((left, right))
    return merged
