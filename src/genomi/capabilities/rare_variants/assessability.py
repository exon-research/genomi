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
    "conflicting_genotypes": "conflicting_calls_at_position",
    "consumer_array_observation": NOT_ASSESSED_ARRAY_ALLELE,
    "complex_projection_unresolved": "overlapping_variant",
    "complex_projection_conflict": "overlapping_variant",
    "overlapping_variant": "overlapping_variant",
    "reference_mismatch": "reference_mismatch",
    "locus_records_truncated": "locus_records_truncated",
}


def matched_genotypes(
    agi_reader: ActiveGenomeIndexReader, matches: dict[observed.Allele, JsonObject]
) -> dict[observed.Allele, JsonObject]:
    """Resolve directly matched alleles against all calls at their native coordinates."""
    if not matches:
        return {}
    genotypes = {}
    with agi_reader.locus_genotypes() as agi_resolver:
        for allele, match in matches.items():
            sample = match["sample_variant"]
            support = agi_resolver.resolve_locus_genotype(
                sample["chrom"], sample["pos"], allele[2], allele[3],
                min_depth=DEPTH.value(), min_genotype_quality=GQ.value(),
            )
            issue = _matched_issue(support)
            genotypes[allele] = observed.genotype_evidence(match, support, issue)
    return genotypes


def _matched_issue(support: JsonObject) -> str | None:
    site = support["site_observation"]
    if site.get("alt_allele_count"):
        if site["matched_by"] == "consumer_array_letter_genotype":
            # An assayed allele has a count, but no sequencing metrics.
            return None
        if site["matched_by"] == "exact_variant":
            if support["support_status"] == "supported":
                return None
            return observed.quality_issue(support["sample_observation"]) or "genotype_unresolved"
    return _SITE_STATE_REASONS.get(site["site_status"], "genotype_unresolved")


def allele_reasons(
    reader: ActiveGenomeIndexReader,
    listed: set[observed.Allele],
    genotypes: dict[observed.Allele, JsonObject],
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
    other_calls: dict[observed.Allele, Span] = {}
    for allele in listed:
        chrom, pos, ref, _ = allele
        span = mapped[chrom, pos, pos + len(ref) - 1]
        if not span:
            reasons[allele] = NOT_ASSESSED_COORDINATES
            continue
        call = calls[span[:2]]
        reason = _not_assessed_reason(allele, call, scope)
        mask = masks[span]
        if reason != NOT_ASSESSED_NO_CALL and mask and (mask == "conflicting_calls" or allele not in genotypes):
            reason = _SITE_STATE_REASONS.get(mask, mask)
        elif allele in genotypes:
            reason = reason or genotypes[allele].get("issue")
        elif len(ref) > 1 and reason in (None, LIMITED_REFERENCE):
            intervals.setdefault(span, []).append(allele)
        elif reason is None and call["record_kind"] in {"array_call", "variant_call"}:
            other_calls[allele] = span
        reasons[allele] = reason
    # A different ALT, a non-nucleotide probe, or a projected event can
    # occupy the same anchor. Only an allele-specific negative assesses it.
    if other_calls:
        with reader.locus_genotypes() as agi_resolver:
            for allele, (chrom, pos, _) in other_calls.items():
                support = agi_resolver.resolve_locus_genotype(
                    chrom, pos, allele[2], allele[3],
                    min_depth=DEPTH.value(), min_genotype_quality=GQ.value(),
                )
                if support["support_status"] != "not_observed":
                    state = support["site_observation"]["site_status"]
                    reasons[allele] = _SITE_STATE_REASONS.get(state, "genotype_unresolved")
    if intervals:
        results = reader.classify_reference_intervals(list(intervals), **floors)
        for alleles, call in zip(intervals.values(), results, strict=True):
            for allele in alleles:
                reasons[allele] = _not_assessed_reason(allele, call, scope)
    return reasons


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
    if anchor := call.get("anchor_ref"):
        length = min(len(anchor), len(allele[2]))
        if anchor[:length].upper() != allele[2][:length].upper():
            return "reference_mismatch"
    if call["state"] == "low_quality_call":
        return call["issue"]
    if call["state"] != "called":
        return _SITE_STATE_REASONS.get(call["state"], call["state"])
    if call["record_kind"] == "array_call" and not (len(allele[2]) == 1 and len(allele[3]) == 1):
        return NOT_ASSESSED_ARRAY_ALLELE
    return None
