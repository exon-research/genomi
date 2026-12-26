"""Compare complete calls on the sequence shared by distinct VCF anchors.

A substitution can be projected to an interval it covers. Retain each
record's declared ALTs so split records constrain only their own copies.
Reconcile at each anchor before comparing genotypes across anchors. No new
alleles, phase or quality support can be supplied by this comparison.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from ..coordinates import chromosome_aliases
from ._agi_query import read_region
from .anchor_calls import AnchorCall, phase_set, reconcile_calls
from .filtering import is_passing_call
from .observations import called_indices, normalize_allele
from .record_kinds import is_reference_block_record
from .reference_quality import BlockPolicy

MAX_LOCUS_RECORDS = 500


@dataclass(frozen=True)
class Overlap:
    status: str
    calls: tuple[AnchorCall, ...] = ()


UNRESOLVED = Overlap("complex_projection_unresolved")
AGREE = Overlap("concordant")


def _slice_call(row: dict[str, Any], left: int, right: int) -> AnchorCall | None:
    """Take an inclusive substring only when copy offsets are meaningful."""
    ref = normalize_allele(row["ref"] or "")
    alleles = [ref, *(normalize_allele(a) for a in row["alts"])]
    indices = called_indices(row["genotype"], alleles[1:])
    start, stop = left - row["pos"], right + 1 - row["pos"]
    if not indices or not 0 <= start < stop <= len(ref) or set(ref) - set("ACGT"):
        return None
    copies = [alleles[i] for i in indices]
    if any(len(a) != len(ref) or set(a) - set("ACGT") for a in copies):
        return None
    segment = ref[start:stop]
    alts = tuple(
        a[start:stop] for a in alleles[1:] if len(a) == len(ref)
        and not set(a) - set("ACGT") and a[start:stop] != segment
    )
    return AnchorCall(
        tuple(a[start:stop] for a in copies), segment, alts, phase_set(row["genotype"], row.get("sample") or {})
    )


def _compare(groups: list[list[dict[str, Any]]], left: int, right: int) -> Overlap:
    # Preserve phase across the whole intersection. Two matching single-base
    # counts cannot prove the two changes occur on the same copy.
    all_calls = []
    genotypes = set()
    for group in groups:
        calls = []
        for row in group:
            if row["end"] < right:
                continue
            call = _slice_call(row, left, right)
            if call is None:
                return UNRESOLVED
            calls.append(call)
        if calls:
            all_calls.extend(calls)
            genotypes.add(reconcile_calls(calls))
    if len({c.ref for c in all_calls}) != 1:
        return Overlap("reference_mismatch", tuple(all_calls))
    if None in genotypes or len(genotypes) != 1 or reconcile_calls(all_calls) is None:
        return Overlap("conflicting_genotypes", tuple(all_calls))
    return AGREE


def compare_overlaps(
    records: list[dict[str, Any]], pos: int, end: int, sample: int | None,
) -> Overlap | None:
    """Assess independent passing calls on and inside the queried REF span."""
    groups = defaultdict(list)
    for row in records:
        if row.get("sample_index") != sample or not is_passing_call(row.get("filter"), row.get("sample")):
            continue
        # An explicit 0/0 GT has a known REF at its position. A gVCF
        # block's interior cannot inherit that sequence.
        if not row.get("is_variant") and not (is_reference_block_record(row) and row["pos"] >= pos):
            continue
        if row["pos"] <= end and row["end"] >= pos:
            if is_reference_block_record(row):
                row = {**row, "end": row["pos"]}
            groups[row["pos"]].append(row)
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
            check = _compare(active, left, right)
            if check.status in {"conflicting_genotypes", "reference_mismatch"}:
                return check
            if result is None or check == UNRESOLVED:
                result = check
    return result


def site_overlap(
    connection: sqlite3.Connection, chrom: str, pos: int, length: int, sample: int | None,
    *, spanning: bool, blocks: BlockPolicy,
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
        sequencing_blocks=blocks, limit=MAX_LOCUS_RECORDS + 1,
    )
    if len(rows) > MAX_LOCUS_RECORDS:
        return UNRESOLVED
    return compare_overlaps(rows, pos, end, sample)
