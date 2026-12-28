"""Count site FILTER once per sample row, independently of FORMAT/FT and GT.

Intake counts input rows before reference omission or coalescing. Sample
QC and statistics recomputed after merging calls count retained rows.
"""

from collections.abc import Iterable


def site_filter_bucket(value: str | None) -> str:
    if value == "PASS":
        return "pass_records"
    if value == ".":
        return "unassessed_filter_records"
    if not value:
        return "invalid_filter_records"
    # One or more failed filter labels still describe a single observation.
    return "fail_records"


def site_filter_counts(histogram: Iterable[tuple[str, int]] = ()) -> dict[str, int]:
    counts = {
        "pass_records": 0,
        "fail_records": 0,
        "unassessed_filter_records": 0,
        "invalid_filter_records": 0,
    }
    for value, count in histogram:
        counts[site_filter_bucket(value)] += count
    return counts
