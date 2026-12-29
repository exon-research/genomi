"""Conservative reference evidence across closed genomic intervals."""

from __future__ import annotations

from typing import Any

from ..runtime.parameters.observations import BLOCK_DEPTH
from .filtering import is_passing_call
from .observations import called_indices
from .reference_quality import SEQUENCING_MIN_DP
from .record_kinds import is_reference_block_record

LIMITED_REFERENCE = "limited_reference_block_depth"
LIMITED_MINIMUM = 8


class ReferenceOverlaps:
    """Compare retained REF text and ploidy over overlapping calls per sample."""

    def __init__(self):
        self._ploidies: dict[int, dict[int, int]] = {}
        self._literals: dict[int, dict[tuple[int, str], int]] = {}

    def add(self, sample: int, pos: int, end: int, ref: str, genotype: str) -> int | None:
        """Return the last conflicting base for this row in start order."""
        ploidies = self._ploidies.setdefault(sample, {})
        ploidy = len(called_indices(genotype, []))
        conflict = 0
        for copies, through in ploidies.items():
            if copies != ploidy and through >= pos:
                conflict = max(conflict, min(through, end))
        ploidies[ploidy] = max(ploidies.get(ploidy, 0), end)
        # END extends coverage and ploidy, never the literal reference sequence.
        active = self._literals.setdefault(sample, {})
        ref = ref.upper()
        for key, through in list(active.items()):
            left, other_ref = key
            offset = pos - left
            if through < pos or offset >= len(other_ref):
                del active[key]
                continue
            shared = other_ref[offset:offset + len(ref)]
            if not ref.startswith(shared):
                conflict = max(conflict, min(through, end))
        key = pos, ref
        active[key] = max(active.get(key, 0), end)
        return conflict or None


def conflicting_reference_sample(blocks: list[dict[str, Any]]) -> int | None:
    """Find contradictory anchors or ploidy before resolving any interior sequence."""
    if len(blocks) > 1:
        overlaps = ReferenceOverlaps()
        for row in sorted(blocks, key=lambda r: r["pos"]):
            if overlaps.add(row["sample_index"], row["pos"], row["end"], row["ref"], row["genotype"]):
                return row["sample_index"]
    return None


def reference_issue(
    record: dict[str, Any], *, min_depth: int | None, min_genotype_quality: int | None
) -> str | None:
    """Use the same reference criteria for point, interval and panel reads."""
    if not is_passing_call(record.get("filter"), record.get("sample")):
        return "filtered"
    limited = False
    if min_depth is not None:
        depth = record.get("depth")
        if depth is None:
            return "missing_depth"
        if depth < min_depth:
            minimum = (record.get("sample") or {}).get("MIN_DP", "")
            if not is_reference_block_record(record) or not minimum.isdecimal() or int(minimum) != depth:
                return "low_depth"
            # A block minimum is a bound, not a measurement at each site.
            # Report limited evidence only if all other quality checks pass.
            if not LIMITED_MINIMUM <= depth < BLOCK_DEPTH.default:
                return "low_block_minimum_depth"
            limited = True
    if min_genotype_quality is not None and record.get("reference_quality_basis") != SEQUENCING_MIN_DP:
        if record.get("genotype_quality") is None:
            return "missing_genotype_quality"
        if record["genotype_quality"] < min_genotype_quality:
            return "low_genotype_quality"
    return LIMITED_REFERENCE if limited else None


def reference_segments(
    records: list[dict[str, Any]],
    start: int,
    end: int,
    *,
    min_depth: int | None = None,
    min_genotype_quality: int | None = None,
    masks: tuple[tuple[int, int, str], ...] = (),
) -> tuple[list[tuple[int, int]], set[str]]:
    """Mask overlaps with no-calls, variants and unusable reference records.

    Without thresholds this yields raw unfiltered reference coverage only.
    """
    segments = []
    gaps = [(left, right) for left, right, _ in masks]
    issues = {reason for _, _, reason in masks}
    overlaps = ReferenceOverlaps()
    for row in sorted(records, key=lambda row: row["pos"]):
        span = max(start, int(row["pos"])), min(end, int(row["end"]))
        if span[0] > span[1]:
            continue
        if not is_reference_block_record(row):
            gaps.append(span)
            continue
        issue = reference_issue(row, min_depth=min_depth, min_genotype_quality=min_genotype_quality)
        if issue is not None:
            issues.add(issue)
        if issue is None:
            segments.append(span)
            conflict = overlaps.add(row["sample_index"], row["pos"], row["end"], row["ref"], row["genotype"])
            if conflict is not None:
                gaps.append((span[0], min(span[1], conflict)))
                issues.add("conflicting_calls")
        else:
            gaps.append(span)
    return _subtract_gaps(_merge_segments(segments), _merge_segments(gaps)), issues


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
