"""Compare complete calls on the sequence shared by distinct VCF anchors.

A substitution can be projected to an interval it covers. Retain each
record's declared ALTs so split records constrain only their own copies.
Reconcile at each anchor before comparing genotypes across anchors. No new
alleles, phase or quality support can be supplied by this comparison.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any

from ..coordinates import chromosome_aliases
from ._agi_query import read_region
from .agi_bounds import evidence_exclusion
from .anchor_calls import AnchorCall, calls_conflict, reconcile_calls
from .coordinate_build import ContigBounds
from .phase_sets import Phase, constrained_copies, phase_links, text_phase_sets
from .filtering import is_passing_call
from .observations import called_indices, normalize_allele
from .record_kinds import is_reference_block_record
from .reference_quality import BlockPolicy

MAX_LOCUS_RECORDS = 500


@dataclass(frozen=True)
class Overlap:
    status: str
    calls: tuple[AnchorCall, ...] = ()
    exclusion: str | None = None


UNRESOLVED = Overlap("complex_projection_unresolved")
AGREE = "concordant"


def read_text_phase_sets(connection: sqlite3.Connection) -> bool | None:
    """Read every retained FORMAT declaration once per batch, including duplicates."""
    rows = connection.execute(
        "select line from source_header_lines where line glob '##FORMAT=*' order by line_number"
    )
    return text_phase_sets(line for (line,) in rows)


def agi_phase_links(
    row: sqlite3.Row | dict[str, Any], sample: dict[str, str], *, text_ps: bool | None,
) -> Phase | None:
    # Only the primary VCF's header is retained. A supplemental call
    # (negative offset) must not inherit its text labels.
    return phase_links(row["genotype"], sample, text_ps=text_ps if row["offset"] >= 0 else False)


def _whole_call(row: dict[str, Any], *, text_ps: bool | None) -> AnchorCall | None:
    ref = normalize_allele(row["ref"] or "")
    alts = tuple(normalize_allele(a) for a in row["alts"])
    indices = called_indices(row["genotype"], list(alts))
    if not indices or not ref or set(ref) - set("ACGT"):
        return None
    copies = tuple((ref, *alts)[i] for i in indices)
    if any(len(a) != len(ref) or set(a) - set("ACGT") for a in copies):
        return None
    return AnchorCall(copies, ref, alts, agi_phase_links(row, row.get("sample") or {}, text_ps=text_ps))


def _phased_copies(
    calls: list[AnchorCall], merged: tuple[str, ...], phase: Phase,
) -> tuple[str, ...] | None:
    """A split zero may denote a different ALT. Fill only forced copies."""
    # PSL can give the same copy another position in the next record.
    # Reuse a whole call directly when its allele counts already agree.
    for call in calls:
        if call.phase == phase and tuple(sorted(call.bases)) == merged:
            return call.bases
    assigned = constrained_copies(calls, merged)
    if assigned is None:
        return None
    known = {i: assigned[key] for i, key in enumerate(phase) if key in assigned}
    remaining = Counter(merged) - Counter(known.values())
    if len(remaining) > 1:
        return None
    filler = next(iter(remaining), "")
    return tuple(known.get(i, filler) for i in range(len(merged)))


def _project_group(
    rows: list[dict[str, Any]], left: int, right: int, *, text_ps: bool | None,
) -> tuple[AnchorCall, ...] | None:
    """Resolve the original genotype before distinct ALTs can project to the same substring."""
    calls = []
    for row in rows:
        call = _whole_call(row, text_ps=text_ps)
        if call is None:
            return None
        calls.append(call)
    merged = reconcile_calls(calls)
    start, stop = left - rows[0]["pos"], right + 1 - rows[0]["pos"]
    if start < 0 or any(stop > len(c.ref) for c in calls):
        return None
    if merged is None:
        # Different REF lengths can only be compared as equivalent,
        # complete calls with proven unchanged suffixes.
        if calls_conflict(calls):
            return None
        copies = [(c.phase, c.bases) for c in calls]
    else:
        phases = dict.fromkeys(c.phase for c in calls if c.phase)
        copies = [(ps, _phased_copies(calls, merged, ps)) for ps in phases] or [(None, merged)]
    segment = calls[0].ref[start:stop]
    projected = []
    for ps, ordered in copies:
        if ordered is None:
            return None
        bases = tuple(a[start:stop] for a in ordered)
        projected.append(AnchorCall(bases, segment, tuple(sorted(set(bases) - {segment})), ps))
    return tuple(projected)


def _compare(groups: list[list[dict[str, Any]]], left: int, right: int, *, text_ps: bool | None) -> Overlap:
    # Compare entire intersections to retain which bases occur on the same copy.
    calls = []
    for group in groups:
        rows = [r for r in group if r["end"] >= right]
        if rows:
            projected = _project_group(rows, left, right, text_ps=text_ps)
            if projected is None:
                return UNRESOLVED
            calls.extend(projected)
    if len({c.ref for c in calls}) != 1:
        return Overlap("reference_mismatch", tuple(calls))
    if len({tuple(sorted(c.bases)) for c in calls}) != 1 or reconcile_calls(calls) is None:
        return Overlap("conflicting_genotypes", tuple(calls))
    return Overlap(AGREE, tuple(calls))


def _groups(
    records: list[dict[str, Any]], pos: int, end: int, sample: int | None,
) -> dict[int, list[dict[str, Any]]]:
    groups = defaultdict(list)
    for row in records:
        if row.get("sample_index") != sample or not is_passing_call(row.get("filter"), row.get("sample")):
            continue
        # An explicit 0/0 GT covers its literal REF. A gVCF block cannot
        # supply bases beyond that sequence from its END coordinate.
        if not row.get("is_variant") and not (is_reference_block_record(row) and row["pos"] >= pos):
            continue
        if row["pos"] <= end and row["end"] >= pos:
            if is_reference_block_record(row):
                row = {**row, "end": row["pos"] + max(1, len(row["ref"] or "")) - 1}
            groups[row["pos"]].append(row)
    return groups


def compare_projection(
    records: list[dict[str, Any]], pos: int, sample: int | None, *, text_ps: bool | None,
) -> Overlap | None:
    """Reconcile split calls even if every record has the same upstream anchor."""
    groups = _groups(records, pos, pos, sample)
    if sum(map(len, groups.values())) < 2:
        return None
    return _compare(list(groups.values()), pos, pos, text_ps=text_ps)


def compare_overlaps(
    records: list[dict[str, Any]], pos: int, end: int, sample: int | None, *, text_ps: bool | None,
) -> Overlap | None:
    """Assess independent passing calls on and inside the queried REF span."""
    groups = _groups(records, pos, end, sample)
    if len(groups) < 2:
        return None

    result = None
    # Resolve each overlapping run up to a call boundary. Adjacent
    # independent rows inside a longer call need separate comparisons.
    for left in sorted({max(pos, start) for start in groups}):
        at_left = [[r for r in group if r["pos"] <= left <= r["end"]] for group in groups.values()]
        active = [group for group in at_left if group]
        if len(active) < 2:
            continue
        for right in sorted({min(end, r["end"]) for group in active for r in group}):
            if sum(any(r["end"] >= right for r in group) for group in active) < 2:
                continue
            check = _compare(active, left, right, text_ps=text_ps)
            if check.status in {"conflicting_genotypes", "reference_mismatch"}:
                return check
            if result is None or check == UNRESOLVED:
                result = check
    return result


def site_overlap(
    connection: sqlite3.Connection, chrom: str, pos: int, length: int, sample: int | None,
    *, spanning: bool, blocks: BlockPolicy, bounds: ContigBounds, text_ps: bool | None,
) -> Overlap | None:
    """Only decode full records for the uncommon sites with multiple anchors."""
    end = pos + length - 1
    if not spanning and not any(
        connection.execute(
            "select 1 from records indexed by records_region_idx "
            "where chrom=? and pos>? and pos<=? limit 1", (alias, pos, end)
        ).fetchone()
        for alias in chromosome_aliases(chrom)
    ):
        return None
    rows = read_region(
        connection, chrom, pos, end, variants_only=False, pass_only=False,
        sequencing_blocks=blocks, limit=MAX_LOCUS_RECORDS + 1, sample_index=sample,
    )
    if reason := evidence_exclusion(bounds, chrom, pos, end, rows):
        return Overlap("out_of_scope_for_input", exclusion=reason)
    if len(rows) > MAX_LOCUS_RECORDS:
        return UNRESOLVED
    return compare_overlaps(rows, pos, end, sample, text_ps=text_ps)
