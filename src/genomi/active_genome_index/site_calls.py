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
from functools import lru_cache
from typing import Any

from ..coordinates import chromosome_aliases
from .anchor_calls import AnchorCall, calls_conflict
from .agi_phase import PhaseSources
from .coordinate_build import ContigBounds
from .overlap_calls import AGREE, site_overlap
from .event_masks import EventMasks
from .observations import normalize_allele
from .intervals import covering_sql, panel_span_join
from .reference_quality import BlockPolicy, block_policy, mark_reference_quality
from .reference_coverage import LIMITED_REFERENCE, ReferenceOverlaps, reference_issue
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
SITE_INCOMPLETE = "incomplete_reference_interval"
SITE_OVERLAP = "overlapping_variant"
SITE_OUT_OF_SCOPE = "out_of_scope_for_input"
SITE_CALL_STATES = (
    SITE_INCOMPLETE, SITE_OVERLAP, SITE_CALLED, SITE_LOW_QUALITY_CALL, SITE_NO_CALL, SITE_NO_RECORD,
    SITE_CONFLICT, SITE_OUT_OF_SCOPE,
)

# An array reads a fixed set of positions. A callset that lists only variant
# sites does not say whether an unlisted position was read as reference.
SCOPE_ARRAY_POSITIONS = "array_positions"
SCOPE_VARIANT_SITES_ONLY = "variant_sites_only"
SCOPE_VARIANT_SITES_AND_REFERENCE_BLOCKS = "variant_sites_and_reference_blocks"
CALLSET_SCOPES = (SCOPE_ARRAY_POSITIONS, SCOPE_VARIANT_SITES_ONLY, SCOPE_VARIANT_SITES_AND_REFERENCE_BLOCKS)

_STATE_RANK = {SITE_CALLED: 0, SITE_LOW_QUALITY_CALL: 1, SITE_NO_CALL: -1}
_COLUMNS = """
    r.pos, r.end, r.ref as anchor_ref, r.sample_index,
    r.offset, r.record_kind, r.alt, r.filter, r.genotype, r.depth, r.genotype_quality, r.observed_alleles,
    case when instr(r.format, 'FT') or instr(r.format, 'MIN_DP') or (:blocks and r.genotype_quality = 0) then r.format end as format,
    case when instr(r.format, 'FT') or instr(r.format, 'MIN_DP') or (:blocks and r.genotype_quality = 0) then r.sample end as sample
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

    if holds(RECORD_KIND_REFERENCE_BLOCK):
        return SCOPE_VARIANT_SITES_AND_REFERENCE_BLOCKS
    if holds(RECORD_KIND_ARRAY_CALL, RECORD_KIND_ARRAY_NO_CALL) and not (
        holds(RECORD_KIND_NO_CALL) or connection.execute("select 1 from records where is_variant=1 limit 1").fetchone()
    ):
        return SCOPE_ARRAY_POSITIONS
    return SCOPE_VARIANT_SITES_ONLY


def _panel_contigs(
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


def classify_site_calls(
    connection: sqlite3.Connection,
    sites: Sequence[tuple[str, int]],
    *,
    bounds: ContigBounds,
    min_depth: int,
    min_genotype_quality: int,
    min_block_depth: int | None = None,
) -> list[JsonObject]:
    """Report state, record kind and any quality issue in input order.

    A covering deletion or discordant observed alleles block assessment.
    Genotypes must satisfy the requested quality floors. Arrays report
    direct genotypes without sequencing metrics. An explicit reference
    anchor supplies its REF for allele checks. A block's interior does not
    inherit the base at its start.
    """

    calls: dict[tuple[int, int], sqlite3.Row] = {}
    duplicates: dict[tuple[int, int], list[AnchorCall]] = {}
    overlapping_blocks: dict[tuple[int, int], list[sqlite3.Row]] = {}
    conflicts: set[int] = set()
    excluded: dict[int, str] = {}
    best: dict[int, JsonObject] = {}
    spanning_variants: set[int] = set()
    spans: dict[tuple[int, int], int] = {}
    if sites:
        contigs = _panel_contigs(connection, sites)
        connection.execute("drop table if exists _agi_site_call_sites")
        connection.execute(
            "create temp table _agi_site_call_sites (site_index integer not null, chrom text not null, pos integer not null)"
        )
        try:
            connection.executemany(
                "insert into _agi_site_call_sites(site_index, chrom, pos) values (?, ?, ?)",
                (
                    (site_index, chrom_value, int(pos))
                    for site_index, (chrom, pos) in enumerate(sites)
                    if 1 <= pos < 2**31
                    for chrom_value in contigs[str(chrom)]
                ),
            )
            blocks = block_policy(connection)
            sources = PhaseSources.read(connection)
            for query in (
                f"""
                select s.site_index, 0 as interior,
                    case when instr(r.format, 'PS') then r.format end as phase_format,
                    case when instr(r.format, 'PS') then r.sample end as phase_sample,
                    {_COLUMNS}
                from _agi_site_call_sites s
                cross join records r on r.chrom = s.chrom and r.pos = s.pos
                """,
                f"""
                select s.site_index, 1 as interior, {_COLUMNS}
                {panel_span_join(connection, "_agi_site_call_sites", len(sites))}
                """,
            ):
                for row in connection.execute(query, {"blocks": blocks.enabled}):
                    site_index = int(row["site_index"])
                    if reason := bounds.span_exclusion(sites[site_index][0], row["pos"], row["end"], row["anchor_ref"]):
                        excluded[site_index] = reason
                        continue
                    if row["interior"] and row["record_kind"] == RECORD_KIND_VARIANT_CALL:
                        spanning_variants.add(site_index)
                        continue
                    candidate = classify_record(
                        row, blocks, min_depth=min_depth, min_genotype_quality=min_genotype_quality,
                        min_block_depth=min_block_depth,
                    )
                    if not row["interior"] and row["record_kind"] == RECORD_KIND_REFERENCE_BLOCK:
                        candidate["anchor_ref"] = row["anchor_ref"]
                    state = candidate["state"]
                    if row["interior"] and row["record_kind"] == RECORD_KIND_REFERENCE_BLOCK and state == SITE_CALLED:
                        key = site_index, row["sample_index"]
                        previous = calls.setdefault(key, row)
                        if previous is not row and previous["record_kind"] == RECORD_KIND_REFERENCE_BLOCK:
                            overlapping_blocks.setdefault(key, [previous]).append(row)
                    # Passing GTs can contradict each other even if one lacks
                    # DP or GQ. A weak row never upgrades the site's quality.
                    if (not row["interior"] and row["observed_alleles"]
                            and state != SITE_NO_CALL and candidate.get("issue") != "filtered"):
                        key = site_index, row["sample_index"]
                        if row["record_kind"] == RECORD_KIND_VARIANT_CALL and len(row["anchor_ref"] or "") > 1:
                            spans[key] = max(spans.get(key, 0), len(row["anchor_ref"]))
                        previous = calls.setdefault(key, row)
                        if previous is not row:
                            if key not in duplicates:
                                duplicates[key] = [_anchor_call(previous, sources=sources)]
                            duplicates[key].append(_anchor_call(row, sources=sources))
                            if row["record_kind"] == RECORD_KIND_VARIANT_CALL:
                                calls[key] = row
                    current = best.get(site_index)
                    if current is None or _priority(candidate) < _priority(current):
                        best[site_index] = candidate
        finally:
            connection.execute("drop table if exists _agi_site_call_sites")
    for (index, _sample), group in duplicates.items():
        if calls_conflict(group):
            conflicts.add(index)
    for (index, sample), rows in overlapping_blocks.items():
        overlaps = ReferenceOverlaps()
        for row in sorted(rows, key=lambda r: r["pos"]):
            if overlaps.add(sample, row["pos"], row["end"], row["anchor_ref"], row["genotype"]):
                conflicts.add(index)
                break
    # Only positions with a multi-base anchor or a covering variant
    # require the full raw GTs. Never upgrade a weak or absent anchor.
    if spanning_variants or spans:
        reviewed = set()
        for key, anchor in calls.items():
            index, sample = key
            if (index in conflicts or anchor["record_kind"] != RECORD_KIND_VARIANT_CALL
                    or (key not in spans and index not in spanning_variants)):
                continue
            chrom, pos = sites[index]
            overlap = site_overlap(
                connection, chrom, pos, spans.get(key, 1), sample,
                spanning=index in spanning_variants, blocks=blocks, bounds=bounds, sources=sources,
            )
            if overlap is not None and overlap.exclusion:
                excluded[index] = overlap.exclusion
            elif overlap is not None and overlap.status != AGREE:
                conflicts.add(index)
            else:
                reviewed.add(index)
        spanning_variants -= reviewed
    # A spanning deletion cannot produce an interior call or support
    # reference inference from an overlapping block.
    for index in spanning_variants:
        existing = best.get(index)
        if not existing or existing["record_kind"] == RECORD_KIND_REFERENCE_BLOCK:
            best[index] = {"state": SITE_OVERLAP}
        elif existing["state"] != SITE_NO_CALL:
            conflicts.add(index)
    masks = EventMasks(connection)
    results = []
    for index, (chrom, pos) in enumerate(sites):
        if reason := excluded.get(index) or bounds.span_exclusion(chrom, pos, pos):
            results.append({"state": SITE_OUT_OF_SCOPE, "reason": reason})
            continue
        call = best.get(index, {"state": SITE_NO_RECORD})
        reason = masks.reason(chrom, pos, pos)
        if call["state"] != SITE_NO_CALL:
            if index in conflicts or reason == SITE_CONFLICT:
                call = {"state": SITE_CONFLICT}
            elif reason and call.get("record_kind") != RECORD_KIND_VARIANT_CALL:
                call = {"state": reason}
        results.append(call)
    return results


def _anchor_call(row: sqlite3.Row, *, sources: PhaseSources) -> AnchorCall:
    bases = tuple(json.loads(row["observed_alleles"]))
    if row["record_kind"] == RECORD_KIND_ARRAY_CALL:
        return AnchorCall(bases, None, (), None)
    sample = parse_sample(row["phase_format"], row["phase_sample"])
    alts = tuple(normalize_allele(alt) for alt in (row["alt"] or ".").split(","))
    return AnchorCall(bases, normalize_allele(row["anchor_ref"]), alts, sources.links(row, sample))


def _priority(call: JsonObject) -> tuple[bool, int, bool, str]:
    block = call["record_kind"] == RECORD_KIND_REFERENCE_BLOCK
    rank = _STATE_RANK[call["state"]]
    issue = call.get("issue", "")
    # Any failing block masks a passing one. Never hide a stronger blocker
    # behind a block whose only limitation is its minimum depth.
    return block, -rank if block else rank, issue == LIMITED_REFERENCE, issue


def classify_record(
    row: sqlite3.Row, sequencing_blocks: BlockPolicy, *, min_depth: int, min_genotype_quality: int,
    min_block_depth: int | None = None,
) -> JsonObject:
    kind = row["record_kind"]
    if kind in {RECORD_KIND_NO_CALL, RECORD_KIND_ARRAY_NO_CALL} or _is_no_call_genotype(row["genotype"]):
        return {"state": SITE_NO_CALL, "record_kind": kind}
    record = dict(row)
    record["sample"] = parse_sample(row["format"], row["sample"]) if row["format"] else {}
    if sequencing_blocks and sequencing_blocks.applies(row["offset"]):
        mark_reference_quality(record)
    if kind == RECORD_KIND_ARRAY_CALL:
        issue = reference_issue(record, min_depth=None, min_genotype_quality=None)
    else:
        block = kind == RECORD_KIND_REFERENCE_BLOCK
        if block and min_block_depth is not None:
            minimum = str(record["sample"].get("MIN_DP", ""))
            if minimum.isdecimal() and int(minimum) == record.get("depth"):
                min_depth = min_block_depth
        issue = reference_issue(
            record, min_depth=min_depth if block or min_depth > 0 else None,
            min_genotype_quality=min_genotype_quality if block or min_genotype_quality > 0 else None,
        )
    if issue:
        return {"state": SITE_LOW_QUALITY_CALL, "record_kind": kind, "issue": issue}
    return {"state": SITE_CALLED, "record_kind": kind}


@lru_cache(maxsize=4)
def _interval_query(alias_count: int) -> str:
    marks = ", ".join(f":chrom{i}" for i in range(alias_count))
    return f"""
        select {_COLUMNS} from records r indexed by records_span_idx
        where r.chrom in ({marks}) and {covering_sql(":start")}
        union all
        select {_COLUMNS} from records r indexed by records_region_idx
        where r.chrom in ({marks}) and r.pos between :start and :end
        order by pos
    """


def classify_reference_intervals(
    connection: sqlite3.Connection,
    intervals: Sequence[tuple[str, int, int]],
    *,
    bounds: ContigBounds,
    min_depth: int,
    min_genotype_quality: int,
    min_block_depth: int | None = None,
) -> list[JsonObject]:
    """Require uninterrupted reference evidence, including interior blockers.

    Seek covering spans and then anchors in genomic order. Do not expand to
    individual bases or truncate a dense interval at a display limit.
    """
    blocks = block_policy(connection)
    masks = EventMasks(connection)
    queries = {
        chrom: (_interval_query(len(aliases)), {f"chrom{i}": name for i, name in enumerate(aliases)})
        for chrom, aliases in _panel_contigs(connection, intervals).items() if aliases
    }
    results = []
    for chrom, start, end in intervals:
        if start < 1 or end < start:
            raise ValueError("Expected a closed, one-based reference interval")
        if reason := bounds.span_exclusion(chrom, start, end):
            results.append({"state": SITE_OUT_OF_SCOPE, "reason": reason})
            continue
        rows = ()
        if str(chrom) in queries:
            query, aliases = queries[str(chrom)]
            rows = connection.execute(query, dict(aliases, start=start, end=end, blocks=blocks.enabled))
        through = start - 1
        gap = overlap = False
        references = ReferenceOverlaps()
        worst = {"state": SITE_CALLED, "record_kind": RECORD_KIND_REFERENCE_BLOCK}
        for row in rows:
            if reason := bounds.span_exclusion(chrom, row["pos"], row["end"], row["anchor_ref"]):
                worst = {"state": SITE_OUT_OF_SCOPE, "reason": reason}
                break
            call = classify_record(
                row, blocks, min_depth=min_depth, min_genotype_quality=min_genotype_quality,
                min_block_depth=min_block_depth,
            )
            if call["state"] == SITE_NO_CALL:
                worst = call
                break
            if row["record_kind"] != RECORD_KIND_REFERENCE_BLOCK:
                overlap = True
                continue
            if references.add(row["sample_index"], row["pos"], row["end"], row["anchor_ref"], row["genotype"]):
                worst = {"state": SITE_CONFLICT}
                break
            gap |= row["pos"] > through + 1
            through = max(through, row["end"])
            if _priority(call) < _priority(worst):
                worst = call
        if worst["state"] not in (SITE_NO_CALL, SITE_OUT_OF_SCOPE, SITE_CONFLICT):
            reason = masks.reason(chrom, start, end)
            if reason or overlap:
                worst = {"state": reason or SITE_OVERLAP}
            elif gap or through < end:
                worst = {"state": SITE_INCOMPLETE}
        results.append(worst)
    return results
