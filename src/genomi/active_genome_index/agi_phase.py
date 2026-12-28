"""Bind phase annotations to the individual callset that supplied each AGI row."""

from __future__ import annotations

import json
import sqlite3
from bisect import bisect_left
from dataclasses import dataclass
from operator import itemgetter
from typing import Any

from .phase_sets import PRIMARY_PHASE, Phase, phase_links, text_phase_sets

# Inclusive agi_supplement rowid limits, member number, and scalar PS declaration.
PhaseRange = tuple[int, int, int, bool | None]


def read_phase_ranges(db: sqlite3.Connection) -> tuple[PhaseRange, ...]:
    row = db.execute("select value from metadata where key='agi_phase_ranges'").fetchone()
    if row is None:
        return ()
    raw = json.loads(row[0])
    if not isinstance(raw, list):
        raise ValueError("invalid_phase_ranges")
    previous = 0
    seen = set()
    ranges = []
    for span in raw:
        if not isinstance(span, list) or len(span) != 4:
            raise ValueError("invalid_phase_ranges")
        lo, hi, member, text_ps = span
        if (any(type(n) is not int or n < 0 for n in (lo, hi, member))
                or not previous < lo <= hi or member in seen
                or (text_ps is not None and type(text_ps) is not bool)):
            raise ValueError("invalid_phase_ranges")
        previous = hi
        seen.add(member)
        ranges.append((lo, hi, member, text_ps))
    return tuple(ranges)


@dataclass(frozen=True)
class PhaseSources:
    primary: bool | None
    ranges: tuple[PhaseRange, ...] = ()

    @classmethod
    def read(cls, db: sqlite3.Connection) -> PhaseSources:
        rows = db.execute(
            "select line from source_header_lines where line glob '##FORMAT=*' order by line_number"
        )
        return cls(text_phase_sets(line for (line,) in rows), read_phase_ranges(db))

    def at(self, offset: int) -> tuple[int | None, bool | None]:
        if offset >= 0:
            return PRIMARY_PHASE, self.primary
        index = bisect_left(self.ranges, -offset, key=itemgetter(1))
        if index < len(self.ranges):
            lo, _, member, text_ps = self.ranges[index]
            if lo <= -offset:
                return member, text_ps
        # Older supplements retained no header. Their phase cannot borrow
        # the primary declaration or share an identity with another member.
        return None, None

    def links(self, row: sqlite3.Row | dict[str, Any], sample: dict[str, str]) -> Phase | None:
        member, text_ps = self.at(row["offset"])
        return phase_links(row["genotype"], sample, member=member, text_ps=text_ps)
