"""Seek earlier records covering a locus, without scanning a contig prefix.

Closed, one-based spans go into the smallest aligned bin containing both
endpoints. A covering record must be in one of the query position's ancestor
bins. A root bin captures even cross-boundary or arbitrarily long events.
The index is a candidate filter only. The exact bounds are always checked.
"""

from collections.abc import Sequence
import sqlite3
from typing import Literal

from ..coordinates import chromosome_aliases

# Low three bits distinguish the five levels. Key zero is the root. The
# smallest shift leaves room for the tag even at SQLite's maximum integer.
_SHIFTS = (10, 14, 18, 22, 26)


def _key(position: str, shift: int, level: int) -> str:
    return f"(((({position} - 1) >> {shift}) << 3) | {level})"


def _span_key(prefix: str) -> str:
    # Keep this expression identical in DDL and queries for SQLite's planner.
    clauses = []
    for level, shift in enumerate(_SHIFTS, 1):
        start = _key(prefix + "pos", shift, level)
        end = _key(prefix + "end", shift, level)
        clauses.append(f"when {start} = {end} then {start}")
    return "case " + " ".join(clauses) + " else 0 end"


SPAN_INDEX_SQL = f"""
    create index records_span_idx on records(chrom, {_span_key('')}, pos, end)
    where end > pos
"""


def covering_sql(point: str) -> str:
    """SQL for records r covering a point strictly after their anchor."""
    keys = [_key(point, shift, level) for level, shift in enumerate(_SHIFTS, 1)]
    return f"""
        r.end > r.pos and {_span_key('r.')} in (0, {', '.join(keys)})
        and r.pos < {point} and r.end >= {point}
    """


def panel_contigs(
    connection: sqlite3.Connection,
    targets: Sequence[tuple[str, int]] | Sequence[tuple[str, int, int]],
) -> dict[str, list[str]]:
    """Avoid repeated probes for absent contig spellings on dense panels."""
    names = {str(target[0]) for target in targets}
    aliases = {name: chromosome_aliases(name) for name in names}
    if len(targets) <= 2 * len(names):
        return aliases
    present = {
        spelling for spelling in {alias for group in aliases.values() for alias in group}
        if connection.execute("select 1 from records where chrom = ? limit 1", (spelling,)).fetchone()
    }
    return {name: [alias for alias in group if alias in present] for name, group in aliases.items()}


def panel_span_join(
    connection: sqlite3.Connection,
    table: Literal["_agi_site_call_sites", "_agi_dosage_sites"],
    site_count: int,
) -> str:
    """Select a join order without counting every span in a large genome.

    On dense panels one ordered span scan can beat six B-tree probes per
    alias. Bound the planning probe by panel size. Both plans exclude anchors.
    """
    if site_count >= 1024:
        large = connection.execute(
            "select 1 from records indexed by records_span_idx where end > pos limit 1 offset ?",
            (16 * site_count,),
        ).fetchone()
        if large is None:
            if connection.execute("select 1 from records indexed by records_span_idx where end > pos limit 1").fetchone():
                connection.execute(f"create index {table}_idx on {table}(chrom, pos)")
            return f"""
                from records r indexed by records_span_idx cross join {table} s
                where r.end > r.pos and s.chrom = r.chrom and s.pos > r.pos and s.pos <= r.end
            """
    return f"""
        from {table} s cross join records r indexed by records_span_idx
        where r.chrom = s.chrom and {covering_sql("s.pos")}
    """
