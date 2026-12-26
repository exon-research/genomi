"""Bind a retained panel to its own projected reads and verify the callset context."""

from __future__ import annotations

from . import genome_tracks, read_capture
from ._agi_query import read_region
from .event_masks import EventMasks
from .long_deletions import is_long_deletion, review_span
from .multi_evidence import tracks
from .reference_coverage import LIMITED_REFERENCE, reference_issue
from .reference_quality import block_policy
from ..runtime.parameters.observations import BLOCK_DEPTH, GQ
from ..runtime.parameters.sensitivity import READ_PROFILES, use_thresholds
from .retained_indels import review_spanning
from .paired_windows import WIDTH
from .retained_assessment import MAX_LENGTH, assess_observations, criteria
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
        return None, None, "incomplete_or_masked_flanks"
    rows = read_region(db, chrom, left, right, variants_only=False, pass_only=False,
                       limit=right - left + 2, sequencing_blocks=blocks)
    cursor = left
    ploidies = set()
    minima = []
    limited = False
    for row in sorted(rows, key=lambda row: row["pos"]):
        if (row["record_kind"] != "reference_block" or row["filter"] != "PASS"
                or max(row["pos"], left) != cursor):
            return None, None, "nonreference_or_discontinuous_window"
        cursor = row["end"] + 1
        issue = reference_issue(row, min_depth=BLOCK_DEPTH.default, min_genotype_quality=GQ.value())
        if issue not in (None, LIMITED_REFERENCE):
            return None, None, issue
        if row["pos"] <= end and row["end"] >= pos:
            minima.append(row["depth"])
            limited |= issue == LIMITED_REFERENCE
        ploidies.add({"0": 1, "0/0": 2, "0|0": 2}.get(row["genotype"]))
    if cursor <= right or not limited:
        return None, None, "requires_depth_limited_reference_block"
    ploidy = next(iter(ploidies)) if len(ploidies) == 1 else None
    if chrom in ("X", "Y"):
        start, stop = _NON_PAR.get((build, chrom), (1, 0))
        if not start <= left <= right <= stop or (chrom == "Y" and ploidy != 1):
            return None, None, "unsupported_sex_chromosome_interval"
    elif chrom not in _AUTOSOMES or ploidy != 2:
        return None, None, "unsupported_ploidy"
    return ploidy, min(minima), None if ploidy else "inconsistent_reference_ploidy"


def _projection(panel, members, projections):
    member = panel["member"]
    comparison = members.get(member, {}).get("read_comparison")
    if comparison:
        if comparison.get("relationship") != "same_reads":
            return None
        member = comparison["member"]
    member = members.get(member, {}).get("shared_depth_member", member)
    return member if member in projections else None


def _specialized(db, window, masks, allele):
    chrom, pos, ref, alt = allele
    if chrom in ("M", "MT") and len(ref) == len(alt) == 1:
        points = list(window.interval(chrom, pos, pos))
        return assess_observations(allele, {}, points, ploidy=None)
    if max(len(ref), len(alt)) > MAX_LENGTH:
        return review_span(db, window, masks, allele)
    return None


def deletion_assessments(db, alleles):
    normalized = {a: (a[0].removeprefix("chr"), a[1], a[2].upper(), a[3].upper())
                  for a in alleles if len(a[2]) > MAX_LENGTH and len(a[3]) == 1}
    targets = {k: a for k, a in normalized.items() if is_long_deletion(a)}
    if not targets:
        return {}
    owners = [p["member"] for p in genome_tracks.summaries(db) if p["state"] == "observed"]
    window = ProjectedWindow(db, owners[0]) if len(owners) == 1 else None
    masks = EventMasks(db)
    result = {}
    for key, allele in sorted(targets.items(), key=lambda item: item[1]):
        review = review_span(db, window, masks, allele)
        if window:
            review["track_member"] = window.member
        result[key] = review
    return result


def track_review(db, allele):
    """Direct mitochondrial/long-span observations need no paired target panel."""
    chrom, pos, ref, alt = allele
    if is_long_deletion((chrom, pos, ref.upper(), alt.upper())):
        return deletion_assessments(db, [allele]).get(allele)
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


def _assess(db, window, blocks, masks, build, allele, panel, row, compare):
    chrom, pos, ref, alt = allele
    if special := _specialized(db, window, masks, allele):
        return special
    ploidy, block_minimum, issue = _block_context(db, blocks, masks, build, allele)
    points = list(window.interval(chrom, pos, pos + len(ref) - 1))
    spans = None

    def evaluate():
        nonlocal spans
        result = assess_observations(allele, row, points, ploidy=ploidy)
        if issue and result["reason"] == "unresolved_ploidy":
            result["reason"] = issue
        if result["state"] != "local_sequence_supported":
            return result
        if panel["omitted_pair_links"]:
            return dict(result, state="insufficient_evidence", reason="incomplete_fragment_retention")
        if spans is None:
            spans = window.spanning(panel["member"], chrom, pos, ref, alt)
        return review_spanning(allele, result, spans, row["reference_pairs"])

    current = evaluate()
    if block_minimum is not None:
        current["reference_block_minimum"] = block_minimum
    if compare:
        outcomes = {}
        for name, thresholds in READ_PROFILES.items():
            with use_thresholds(thresholds):
                trial = evaluate()
            outcomes[name] = {key: trial[key] for key in ("state", "reason", "indel_limitation") if key in trial}
        current["profile_outcomes"] = outcomes
    return current


def single_assessment(db, allele, build):
    """Use the indexed exact-allele lookup, with a track fallback for long and mitochondrial calls."""
    if result := assessments(db, [allele], build).get(allele):
        return dict(result, criteria=criteria())
    chrom, _, ref, alt = allele
    if chrom.removeprefix("chr") in ("M", "MT") or max(len(ref), len(alt)) > MAX_LENGTH:
        return track_review(db, allele)
    return None


def assessments(db, alleles, build, *, compare=False):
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
            result[key] = dict(_assess(db, window, blocks, masks, build, allele, panel, rows[allele], compare),
                               panel_member=panel["member"], track_member=member)
    return result
