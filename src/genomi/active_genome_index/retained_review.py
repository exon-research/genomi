"""Bind a retained panel to its own projected reads and verify the callset context."""

from __future__ import annotations

from . import genome_tracks, read_capture
from ._agi_query import read_region
from .event_masks import EventMasks
from .multi_evidence import describe_event, tracks
from .reference_coverage import LIMITED_REFERENCE, reference_issue
from .reference_quality import block_policy
from ..runtime.parameters.observations import BLOCK_DEPTH, GQ, REFERENCE_PAIRS
from .paired_windows import WIDTH
from .retained_assessment import MAX_LENGTH, assess_observations
from .retained_windows import ProjectedWindow

# Unique portions between PAR1 and PAR2 on the GRC assemblies, 1-based inclusive.
_NON_PAR = {
    ("GRCh38", "X"): (2781480, 155701382),
    ("GRCh38", "Y"): (2781480, 56887902),
    ("GRCh37", "X"): (2699521, 154931043),
    ("GRCh37", "Y"): (2649521, 59034049),
}
_AUTOSOMES = {str(i) for i in range(1, 23)}


def _block_context(db, blocks, masks, build, allele):
    chrom, pos, ref, _ = allele
    end = pos + len(ref) - 1
    left, right = pos - WIDTH, end + WIDTH
    if left < 1 or masks.reason(chrom, left, right):
        return None, "incomplete_or_masked_flanks"
    rows = read_region(db, chrom, left, right, variants_only=False, pass_only=False,
                       limit=right - left + 2, sequencing_blocks=blocks)
    cursor = left
    ploidies = set()
    limited = False
    for row in sorted(rows, key=lambda row: row["pos"]):
        if (row["record_kind"] != "reference_block" or row["filter"] != "PASS"
                or max(row["pos"], left) != cursor):
            return None, "nonreference_or_discontinuous_window"
        cursor = row["end"] + 1
        issue = reference_issue(row, min_depth=BLOCK_DEPTH.default, min_genotype_quality=GQ.value())
        if issue not in (None, LIMITED_REFERENCE):
            return None, issue
        if row["pos"] <= end and row["end"] >= pos:
            limited |= issue == LIMITED_REFERENCE
        ploidies.add({"0": 1, "0/0": 2, "0|0": 2}.get(row["genotype"]))
    if cursor <= right or not limited:
        return None, "requires_depth_limited_reference_block"
    ploidy = next(iter(ploidies)) if len(ploidies) == 1 else None
    if chrom in ("X", "Y"):
        start, stop = _NON_PAR.get((build, chrom), (1, 0))
        if not start <= left <= right <= stop or (chrom == "Y" and ploidy != 1):
            return None, "unsupported_sex_chromosome_interval"
    elif chrom not in _AUTOSOMES or ploidy != 2:
        return None, "unsupported_ploidy"
    return ploidy, None if ploidy else "inconsistent_reference_ploidy"


def _projection(panel, members, projections):
    member = panel["member"]
    comparison = members.get(member, {}).get("read_comparison")
    if comparison:
        if comparison.get("relationship") != "same_reads":
            return None
        member = comparison["member"]
    member = members.get(member, {}).get("shared_depth_member", member)
    return member if member in projections else None


def _events(db, chrom, pos, end):
    """Keep reported copy counts, filters and breakpoint bounds beside depth."""
    if not db.execute("select 1 from sqlite_master where type='table' and name='agi_events'").fetchone():
        return []
    rows = db.execute(
        "select * from agi_events "
        "where chrom=? and pos<=? and end>=? order by pos,end,member limit 26",
        (chrom, end, pos),
    )
    return [describe_event(dict(row)) for row in rows]


def _specialized(db, window, masks, allele):
    chrom, pos, ref, alt = allele
    if chrom in ("M", "MT") and len(ref) == len(alt) == 1:
        points = list(window.interval(chrom, pos, pos))
        return assess_observations(allele, {}, points, ploidy=None)
    if max(len(ref), len(alt)) > MAX_LENGTH:
        review = dict(state="specialized_analysis_required", reason="outside_short_allele_scope")
        if len(ref) > MAX_LENGTH and len(ref) <= 100_000 and set(ref) <= set("ACGT"):
            review["span"] = window.span_summary(chrom, pos, ref)
            review["span"]["event_mask"] = masks.reason(chrom, pos, pos + len(ref) - 1)
            events = _events(db, chrom, pos, pos + len(ref) - 1)
            review.update(structural_observations=events[:25], events_truncated=len(events) > 25)
        return review
    return None


def track_review(db, allele):
    """Direct mitochondrial/long-span observations need no paired target panel."""
    chrom, pos, ref, alt = allele
    chrom = chrom.removeprefix("chr")
    if chrom not in ("M", "MT") and max(len(ref), len(alt)) <= MAX_LENGTH:
        return None
    owners = [p["member"] for p in genome_tracks.summaries(db) if p["state"] == "observed"]
    if len(owners) != 1:
        return None
    window = ProjectedWindow(db, owners[0])
    if chrom in ("M", "MT") and not window.block(chrom, 1)[0]:
        chrom = "MT" if chrom == "M" else "M"
    result = _specialized(db, window, EventMasks(db), (chrom, pos, ref.upper(), alt.upper()))
    return dict(result, track_member=owners[0]) if result else None


def _assess(db, window, blocks, masks, build, allele, panel, row):
    chrom, pos, ref, alt = allele
    if special := _specialized(db, window, masks, allele):
        return special
    ploidy, issue = _block_context(db, blocks, masks, build, allele)
    points = list(window.interval(chrom, pos, pos + len(ref) - 1))
    result = assess_observations(allele, row, points, ploidy=ploidy)
    if issue and result["reason"] == "unresolved_ploidy":
        result["reason"] = issue
    if result["state"] == "local_sequence_supported":
        if panel["omitted_pair_links"]:
            return dict(result, state="insufficient_evidence", reason="incomplete_fragment_retention")
        spans = window.spanning(panel["member"], chrom, pos, ref, alt)
        result["spanning_pairs"] = spans
        if not spans or spans["reference"] != row["reference_pairs"] or spans["distinct_sequences"] < REFERENCE_PAIRS.value():
            return dict(result, state="insufficient_evidence", reason="incomplete_spanning_evidence")
        if spans["alternate"] or spans["other"]:
            return dict(result, state="conflicting_evidence", reason="discordant_spanning_sequence")
        result["reason"] = "concordant_spanning_reference"
    return result


def assessments(db, alleles, build):
    original = {a: (a[0].removeprefix("chr"), a[1], a[2].upper(), a[3].upper()) for a in alleles}
    if not original or not read_capture.available(db):
        return {}
    projections = {p["member"] for p in genome_tracks.summaries(db) if p["state"] == "observed"}
    if not projections:
        return {}
    members = {m["member"]: m for m in tracks(db).get("members", [])}
    panels = read_capture.alleles(db, set(original.values()))
    if not panels:
        return {}
    panel, rows = panels[0]
    if not rows and len(panels) == 1:
        return {}
    if build not in ("GRCh37", "GRCh38") or panel["library"]["library"] != f"clinvar-{build.lower()}":
        return {}
    member = _projection(panel, members, projections)
    if len(panels) != 1 or len(projections) != 1:
        # Do not privilege a single lane or pool different measurements.
        return {key: dict(state="insufficient_evidence", reason="multiple_read_libraries")
                for key, a in original.items() if any(a in calls for _, calls in panels)}
    if member is None:
        return {}
    window = ProjectedWindow(db, member)
    blocks, masks = block_policy(db), EventMasks(db)
    result = {}
    for key, allele in sorted(original.items(), key=lambda item: item[1]):
        if allele in rows:
            result[key] = dict(_assess(db, window, blocks, masks, build, allele, panel, rows[allele]),
                               panel_member=panel["member"], track_member=member)
    return result
