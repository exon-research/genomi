"""Stream sparse panels or large annotation tracks against one immutable index."""

from __future__ import annotations

import sqlite3
from array import array
from bisect import bisect_right
from heapq import merge
from typing import Any

from ..coordinates import chromosome_aliases
from ._agi_query import read_region
from .reference_quality import block_policy

# Never make a small panel pay for a contig scan. For dense annotation tracks,
# a compact union of covered positions skips B-tree probes for empty spans.
# This is only an acceleration. All possible hits still use the ordinary reader.
_SCAN_AFTER = 512
_MAX_SPANS = 6_000_000


class _Covered:
    def __init__(self, connection: sqlite3.Connection, aliases: tuple[str, ...], budget: int):
        self.starts, self.ends = array("q"), array("q")
        streams = [
            connection.execute(
                "select pos, end from records indexed by records_region_idx where chrom=? order by pos, end", (name,)
            )
            for name in aliases
        ]
        try:
            for pos, end in merge(*streams, key=lambda row: row[0]):
                # Older indexes may contain invalid inverted spans. Their anchors
                # must still reach the ordinary reader for validation.
                end = max(pos, end)
                if self.ends and pos <= self.ends[-1] + 1:
                    if end > self.ends[-1]:
                        self.ends[-1] = end
                elif len(self.starts) < budget:
                    self.starts.append(pos)
                    self.ends.append(end)
                else:
                    # An incomplete negative filter is unsafe. Fall back to exact lookups.
                    self.starts, self.ends = None, None
                    break
        finally:
            for cursor in streams:
                cursor.close()

    def possible(self, left: int, right: int) -> bool:
        if self.starts is None:
            return True
        i = bisect_right(self.starts, right)
        return i > 0 and self.ends[i - 1] >= left


class SiteLookup:
    def __init__(self, connection: sqlite3.Connection):
        self._db = connection
        self._blocks = block_policy(connection)
        self._counts: dict[str, int] = {}
        self._covered: dict[str, _Covered] = {}
        self._budget = _MAX_SPANS

    def overlapping(self, chrom: str, start: int, end: int, *, limit: int) -> list[dict[str, Any]]:
        covered = self._covered.get(chrom)
        if covered is None and self._budget:
            count = self._counts.get(chrom, 0) + 1
            self._counts[chrom] = count
            if count == _SCAN_AFTER:
                aliases = tuple(chromosome_aliases(chrom))
                covered = _Covered(self._db, aliases, self._budget)
                self._budget -= len(covered.starts) if covered.starts is not None else self._budget
                self._covered[chrom] = covered
        if covered is not None and not covered.possible(start, end):
            return []
        return read_region(
            self._db, chrom, start, end, variants_only=False, pass_only=False, limit=limit,
            sequencing_blocks=self._blocks,
        )
