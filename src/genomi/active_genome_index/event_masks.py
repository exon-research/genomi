"""Closed intervals where combined sources cannot establish a reference call."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator
from operator import itemgetter
import sqlite3

from .reference_coverage import _merge_segments

CONFLICT = "conflicting_calls"
OVERLAP = "overlapping_variant"


def _chromosome(chrom: str) -> str:
    key = chrom.removeprefix("chr")
    return "MT" if key == "M" else key


class EventMasks:
    """Merge each reason independently and seek by the first overlapping end."""

    def __init__(self, connection: sqlite3.Connection):
        self._spans: dict[tuple[str, str], list[tuple[int, int]]] = {}
        if not connection.execute("select 1 from sqlite_master where type='table' and name='agi_masks'").fetchone():
            return
        groups = defaultdict(list)
        for chrom, start, end, reason in connection.execute("select chrom, pos, end, reason from agi_masks"):
            if reason not in (CONFLICT, OVERLAP) or start < 1 or end < start:
                raise ValueError("invalid_agi_event_mask")
            groups[_chromosome(chrom), reason].append((start, end))
        self._spans = {key: _merge_segments(spans) for key, spans in groups.items()}

    def intersect(self, chrom: str, start: int, end: int) -> Iterator[tuple[int, int, str]]:
        key = _chromosome(chrom)
        for reason in (CONFLICT, OVERLAP):
            spans = self._spans.get((key, reason))
            if spans:
                index = bisect_left(spans, start, key=itemgetter(1))
                while index < len(spans) and spans[index][0] <= end:
                    left, right = spans[index]
                    yield max(left, start), min(right, end), reason
                    index += 1

    def reason(self, chrom: str, start: int, end: int) -> str | None:
        if self._spans:
            for _, _, reason in self.intersect(chrom, start, end):
                return reason
        return None
