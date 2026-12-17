"""Assess listed alleles against the scope and quality of the approved AGI."""

from __future__ import annotations

from typing import Any

from ...runtime.parameters.observations import DEPTH, GQ
from ...active_genome_index.reader import ActiveGenomeIndexReader
from ...active_genome_index.reference_coverage import LIMITED_REFERENCE
from ...runtime import liftover
from . import observed_variants as observed

JsonObject = dict[str, Any]
Span = tuple[str, int, int]

NOT_ASSESSED_NOT_ON_ARRAY = "position_not_on_array"
NOT_ASSESSED_REFERENCE_NOT_RECORDED = "reference_calls_not_recorded_by_genome_source"
NOT_ASSESSED_NOT_COVERED = "position_not_covered_by_genome_source"
NOT_ASSESSED_NO_CALL = "no_call_at_position"
NOT_ASSESSED_ARRAY_ALLELE = "array_does_not_assay_this_allele"
NOT_ASSESSED_COORDINATES = "position_not_convertible_to_genome_build"

_NO_RECORD_REASON_BY_SCOPE = {
    "array_positions": NOT_ASSESSED_NOT_ON_ARRAY,
    "variant_sites_only": NOT_ASSESSED_REFERENCE_NOT_RECORDED,
    "variant_sites_and_reference_blocks": NOT_ASSESSED_NOT_COVERED,
}
_SITE_STATE_REASONS = {
    "no_call": NOT_ASSESSED_NO_CALL,
    "conflicting_calls": "conflicting_calls_at_position",
}


def allele_reasons(
    reader: ActiveGenomeIndexReader,
    listed: set[observed.Allele],
    matched: dict[observed.Allele, JsonObject],
    scope: str,
    clinvar_build: str,
    agi_build: str,
    *,
    min_block_depth: int | None = None,
) -> dict[observed.Allele, str | None]:
    """Check anchors once, then require the entire REF span for reference inference.

    Directly observed alleles require a confident genotype, not a reference
    observation over their own deleted bases.
    """
    spans = {(chrom, pos, pos + len(ref) - 1) for chrom, pos, ref, _ in listed}
    mapped = _map_spans(spans, clinvar_build, agi_build)
    sites = sorted({span[:2] for span in mapped.values() if span})
    floors = dict(min_depth=DEPTH.value(), min_genotype_quality=GQ.value())
    if min_block_depth is not None:
        floors["min_block_depth"] = min_block_depth
    calls = dict(zip(sites, reader.classify_site_calls(sites, **floors), strict=True))
    targets = [span for span in mapped.values() if span]
    masks = dict(zip(targets, reader.event_masks_for_intervals(targets), strict=True))
    reasons = {}
    intervals: dict[Span, list[observed.Allele]] = {}
    for allele in listed:
        chrom, pos, ref, _ = allele
        span = mapped[chrom, pos, pos + len(ref) - 1]
        if not span:
            reasons[allele] = NOT_ASSESSED_COORDINATES
            continue
        call = calls[span[:2]]
        reason = _not_assessed_reason(allele, call, scope)
        mask = masks[span]
        if reason != NOT_ASSESSED_NO_CALL and mask and (mask == "conflicting_calls" or allele not in matched):
            reason = _SITE_STATE_REASONS.get(mask, mask)
        elif allele in matched:
            if reason is None:
                reason = _matched_issue(matched[allele])
        elif len(ref) > 1 and reason in (None, LIMITED_REFERENCE):
            intervals.setdefault(span, []).append(allele)
        reasons[allele] = reason
    if intervals:
        results = reader.classify_reference_intervals(list(intervals), **floors)
        for alleles, call in zip(intervals.values(), results, strict=True):
            for allele in alleles:
                reasons[allele] = _not_assessed_reason(allele, call, scope)
    return reasons


def _matched_issue(match: JsonObject) -> str | None:
    # A high-quality different ALT at the same position cannot rescue this one.
    genotype = observed.genotype_evidence(match)
    if genotype["call_confidence"] in {observed.CONFIDENT_CALL, observed.ARRAY_GENOTYPE}:
        return None
    for metric, floor in (("depth", DEPTH.value()), ("genotype_quality", GQ.value())):
        if metric not in genotype:
            return f"missing_{metric}"
        if genotype[metric] < floor:
            return f"low_{metric}"
    return None


def _map_spans(spans: set[Span], clinvar_build: str, agi_build: str) -> dict[Span, Span | None]:
    if liftover.normalize_build(clinvar_build) == liftover.normalize_build(agi_build):
        return {span: span for span in spans}
    try:
        lifter = liftover.get_liftover(clinvar_build, agi_build)
    except liftover.LiftoverConfigurationError:
        return dict.fromkeys(spans)
    converted: dict[Span, Span | None] = {}
    for span in spans:
        chrom, start, end = span
        first = lifter.lift_position_full(chrom, start)
        if first is None or first[2] != "+" or any(
            lifter.lift_position_full(chrom, pos) != (first[0], first[1] + pos - start, "+")
            for pos in range(start + 1, end + 1)
        ):
            converted[span] = None
        else:
            converted[span] = (first[0], first[1], first[1] + end - start)
    return converted


def _not_assessed_reason(allele: observed.Allele, call: JsonObject, callset_scope: str) -> str | None:
    """Why this genome source cannot show whether it carries ``allele``; ``None`` when it can."""

    if call["state"] == "no_record":
        return _NO_RECORD_REASON_BY_SCOPE[callset_scope]
    if call["state"] == "low_quality_call":
        return call["issue"]
    if call["state"] != "called":
        return _SITE_STATE_REASONS.get(call["state"], call["state"])
    if call["record_kind"] == "array_call" and not (len(allele[2]) == 1 and len(allele[3]) == 1):
        return NOT_ASSESSED_ARRAY_ALLELE
    return None
