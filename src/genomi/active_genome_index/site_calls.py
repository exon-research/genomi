"""Say, for many positions at once, whether this genome source holds a call there.

A screen that reports "no variant found" needs to know at which positions the
source could have shown one. A variant or array call assesses its anchor.
Only explicit blocks extend assessment beyond that anchor. A spanning
deletion does not establish independent calls at its interior bases.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

from ..coordinates import chromosome_aliases
from .filtering import is_passing_filter
from .record_kinds import (
    RECORD_KIND_ARRAY_CALL,
    RECORD_KIND_ARRAY_NO_CALL,
    RECORD_KIND_NO_CALL,
    RECORD_KIND_REFERENCE_BLOCK,
    _is_no_call_genotype,
)

JsonObject = dict[str, Any]

SITE_CALLED = "called"
SITE_LOW_QUALITY_CALL = "low_quality_call"
SITE_NO_CALL = "no_call"
SITE_NO_RECORD = "no_record"
SITE_CALL_STATES = (SITE_CALLED, SITE_LOW_QUALITY_CALL, SITE_NO_CALL, SITE_NO_RECORD)

# An array reads a fixed set of positions. A callset that lists only variant
# sites does not say whether an unlisted position was read as reference.
SCOPE_ARRAY_POSITIONS = "array_positions"
SCOPE_VARIANT_SITES_ONLY = "variant_sites_only"
SCOPE_VARIANT_SITES_AND_REFERENCE_BLOCKS = "variant_sites_and_reference_blocks"
CALLSET_SCOPES = (SCOPE_ARRAY_POSITIONS, SCOPE_VARIANT_SITES_ONLY, SCOPE_VARIANT_SITES_AND_REFERENCE_BLOCKS)

_STATE_RANK = {SITE_CALLED: 0, SITE_LOW_QUALITY_CALL: 1, SITE_NO_CALL: 2}
_COLUMNS = "r.record_kind, r.filter, r.genotype, r.depth, r.genotype_quality"
_NEAREST_BLOCKS = 4


def callset_scope(connection: sqlite3.Connection) -> str:
    """Say which positions the indexed genome source can speak for."""

    def holds(*record_kinds: str) -> bool:
        placeholders = ", ".join("?" for _kind in record_kinds)
        return (
            connection.execute(
                f"select 1 from records where record_kind in ({placeholders}) limit 1", record_kinds
            ).fetchone()
            is not None
        )

    if holds(RECORD_KIND_ARRAY_CALL, RECORD_KIND_ARRAY_NO_CALL):
        return SCOPE_ARRAY_POSITIONS
    if holds(RECORD_KIND_REFERENCE_BLOCK):
        return SCOPE_VARIANT_SITES_AND_REFERENCE_BLOCKS
    return SCOPE_VARIANT_SITES_ONLY


def classify_site_calls(
    connection: sqlite3.Connection,
    sites: Sequence[tuple[str, int]],
    *,
    min_depth: int,
    min_genotype_quality: int,
) -> list[JsonObject]:
    """Return one ``{"state", "record_kind"}`` per site, in the order given.

    The state is the best call any record gives over the position:
    ``called`` (a passing genotype at or above the depth and genotype-quality
    floors, or a passing array genotype), ``low_quality_call``, ``no_call``,
    or ``no_record`` when nothing in the index covers the position.
    """

    best: dict[int, tuple[str, str]] = {}
    if sites:
        connection.execute("drop table if exists _agi_site_call_sites")
        connection.execute(
            "create temp table _agi_site_call_sites (site_index integer not null, chrom text not null, pos integer not null)"
        )
        try:
            connection.executemany(
                "insert into _agi_site_call_sites(site_index, chrom, pos) values (?, ?, ?)",
                [
                    (site_index, chrom_value, int(pos))
                    for site_index, (chrom, pos) in enumerate(sites)
                    for chrom_value in chromosome_aliases(str(chrom))
                ],
            )
            connection.execute("create index _agi_site_call_sites_idx on _agi_site_call_sites(chrom, pos)")
            for query in (
                f"""
                select s.site_index, {_COLUMNS}
                from _agi_site_call_sites s
                inner join records r on r.chrom = s.chrom and r.pos = s.pos
                """,
                # A covering block is one of the few blocks that start nearest
                # before the position; reading only those keeps each site an
                # index seek instead of a scan from the chromosome start.
                f"""
                select s.site_index, {_COLUMNS}
                from _agi_site_call_sites s
                inner join spans sp on sp.rowid in (
                    select nearest.rowid from spans nearest
                    where nearest.chrom = s.chrom and nearest.pos < s.pos
                    order by nearest.pos desc
                    limit {_NEAREST_BLOCKS}
                )
                inner join records r on r.offset = sp.offset and r.sample_index = sp.sample_index
                where sp.end >= s.pos
                  and r.record_kind in ('{RECORD_KIND_REFERENCE_BLOCK}', '{RECORD_KIND_NO_CALL}')
                """,
            ):
                for row in connection.execute(query):
                    site_index = int(row["site_index"])
                    state = _record_call_state(row, min_depth=min_depth, min_genotype_quality=min_genotype_quality)
                    current = best.get(site_index)
                    if current is None or _STATE_RANK[state] < _STATE_RANK[current[0]]:
                        best[site_index] = (state, str(row["record_kind"]))
        finally:
            connection.execute("drop table if exists _agi_site_call_sites")
    return [
        {"state": best[site_index][0], "record_kind": best[site_index][1]}
        if site_index in best
        else {"state": SITE_NO_RECORD}
        for site_index in range(len(sites))
    ]


def _record_call_state(row: sqlite3.Row, *, min_depth: int, min_genotype_quality: int) -> str:
    record_kind = str(row["record_kind"])
    if record_kind in {RECORD_KIND_NO_CALL, RECORD_KIND_ARRAY_NO_CALL} or _is_no_call_genotype(row["genotype"]):
        return SITE_NO_CALL
    if not is_passing_filter(row["filter"]):
        return SITE_LOW_QUALITY_CALL
    if record_kind == RECORD_KIND_ARRAY_CALL:
        return SITE_CALLED
    depth = row["depth"]
    genotype_quality = row["genotype_quality"]
    if (depth is not None and depth < min_depth) or (
        genotype_quality is not None and genotype_quality < min_genotype_quality
    ):
        return SITE_LOW_QUALITY_CALL
    return SITE_CALLED
