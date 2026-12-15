"""Say, for many positions at once, whether this genome source holds a call there.

A screen that reports "no variant found" needs to know at which positions the
source could have shown one. A variant or array call assesses its anchor.
Only explicit blocks extend assessment beyond that anchor. A spanning
deletion does not establish independent calls at its interior bases.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from typing import Any

from ..coordinates import chromosome_aliases
from .intervals import panel_span_join
from .filtering import is_passing_call
from .reference_quality import mark_reference_quality, uses_sequencing_blocks
from .reference_coverage import reference_issue
from .vcf import parse_sample
from .record_kinds import (
    RECORD_KIND_ARRAY_CALL,
    RECORD_KIND_ARRAY_NO_CALL,
    RECORD_KIND_NO_CALL,
    RECORD_KIND_REFERENCE_BLOCK,
    RECORD_KIND_VARIANT_CALL,
    _is_no_call_genotype,
)

JsonObject = dict[str, Any]

SITE_CALLED = "called"
SITE_LOW_QUALITY_CALL = "low_quality_call"
SITE_NO_CALL = "no_call"
SITE_NO_RECORD = "no_record"
SITE_CONFLICT = "conflicting_calls"
SITE_CALL_STATES = (SITE_CALLED, SITE_LOW_QUALITY_CALL, SITE_NO_CALL, SITE_NO_RECORD, SITE_CONFLICT)

# An array reads a fixed set of positions. A callset that lists only variant
# sites does not say whether an unlisted position was read as reference.
SCOPE_ARRAY_POSITIONS = "array_positions"
SCOPE_VARIANT_SITES_ONLY = "variant_sites_only"
SCOPE_VARIANT_SITES_AND_REFERENCE_BLOCKS = "variant_sites_and_reference_blocks"
CALLSET_SCOPES = (SCOPE_ARRAY_POSITIONS, SCOPE_VARIANT_SITES_ONLY, SCOPE_VARIANT_SITES_AND_REFERENCE_BLOCKS)

_STATE_RANK = {SITE_CALLED: 0, SITE_LOW_QUALITY_CALL: 1, SITE_NO_CALL: 2}
_COLUMNS = """
    r.record_kind, r.alt, r.filter, r.genotype, r.depth, r.genotype_quality, r.observed_alleles,
    case when instr(r.format, 'FT') or (:blocks and r.genotype_quality = 0) then r.format end as format,
    case when instr(r.format, 'FT') or (:blocks and r.genotype_quality = 0) then r.sample end as sample
"""


def callset_scope(connection: sqlite3.Connection) -> str:
    """Say which positions the indexed genome source can speak for."""

    def holds(*record_kinds: str) -> bool:
        placeholders = ", ".join("?" for _kind in record_kinds)
        return (
            connection.execute(
                f"select 1 from records where record_kind != 'variant_call' and record_kind in ({placeholders}) limit 1",
                record_kinds,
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

    A covering deletion or discordant observed alleles block assessment.
    Genotypes must satisfy the requested quality floors. Arrays report
    direct genotypes without sequencing metrics.
    """

    calls: dict[int, str] = {}
    conflicts: set[int] = set()
    best: dict[int, tuple[str, str]] = {}
    spanning_variants: set[int] = set()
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
            blocks = uses_sequencing_blocks(connection)
            for query in (
                f"""
                select s.site_index, 0 as interior, {_COLUMNS}
                from _agi_site_call_sites s
                cross join records r on r.chrom = s.chrom and r.pos = s.pos
                """,
                f"""
                select s.site_index, 1 as interior, {_COLUMNS}
                {panel_span_join(connection, "_agi_site_call_sites", len(sites))}
                """,
            ):
                for row in connection.execute(query, {"blocks": blocks}):
                    site_index = int(row["site_index"])
                    if row["interior"] and row["record_kind"] == RECORD_KIND_VARIANT_CALL:
                        spanning_variants.add(site_index)
                        continue
                    state = _record_call_state(row, blocks, min_depth=min_depth, min_genotype_quality=min_genotype_quality)
                    if state == SITE_CALLED and not row["interior"] and row["observed_alleles"]:
                        alleles = row["observed_alleles"]
                        previous = calls.setdefault(site_index, alleles)
                        if previous != alleles and sorted(json.loads(previous)) != sorted(json.loads(alleles)):
                            conflicts.add(site_index)
                    current = best.get(site_index)
                    candidate = (state, str(row["record_kind"]))
                    if current is None or _priority(*candidate) < _priority(*current):
                        best[site_index] = candidate
        finally:
            connection.execute("drop table if exists _agi_site_call_sites")
    # A spanning deletion cannot produce an interior call or support
    # reference inference from an overlapping block.
    for index in spanning_variants:
        if index in best:
            if best[index][1] == RECORD_KIND_REFERENCE_BLOCK:
                del best[index]
            elif best[index][0] != SITE_NO_CALL:
                conflicts.add(index)
    return [
        {"state": SITE_CONFLICT}
        if site_index in conflicts
        else {"state": best[site_index][0], "record_kind": best[site_index][1]}
        if site_index in best
        else {"state": SITE_NO_RECORD}
        for site_index in range(len(sites))
    ]


def _priority(state: str, kind: str) -> tuple[bool, int]:
    if kind == RECORD_KIND_REFERENCE_BLOCK:
        return True, -_STATE_RANK[state]
    return False, _STATE_RANK[state]


def _record_call_state(row: sqlite3.Row, sequencing_blocks: bool, *, min_depth: int, min_genotype_quality: int) -> str:
    record_kind = str(row["record_kind"])
    if record_kind in {RECORD_KIND_NO_CALL, RECORD_KIND_ARRAY_NO_CALL} or _is_no_call_genotype(row["genotype"]):
        return SITE_NO_CALL
    sample = parse_sample(row["format"], row["sample"]) if row["format"] else None
    if record_kind == RECORD_KIND_REFERENCE_BLOCK:
        record = dict(row)
        record["sample"] = sample
        if sequencing_blocks:
            mark_reference_quality(record)
        issue = reference_issue(record, min_depth=min_depth, min_genotype_quality=min_genotype_quality)
        return SITE_LOW_QUALITY_CALL if issue else SITE_CALLED
    if not is_passing_call(row["filter"], sample):
        return SITE_LOW_QUALITY_CALL
    if record_kind == RECORD_KIND_ARRAY_CALL:
        return SITE_CALLED
    depth = row["depth"]
    genotype_quality = row["genotype_quality"]
    if (min_depth > 0 and (depth is None or depth < min_depth)) or (
        min_genotype_quality > 0 and (genotype_quality is None or genotype_quality < min_genotype_quality)
    ):
        return SITE_LOW_QUALITY_CALL
    return SITE_CALLED
