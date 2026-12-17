"""Read-backed assessment of a declared allele, separate from genotype calls.

The panel and projected counts describe the same library. They are consistency
checks, never independent votes or a substitute for genotype likelihoods.
"""

from __future__ import annotations

from ..runtime.parameters.observations import DIRECTION, READ_DEPTH, REFERENCE_PAIRS
from .paired_windows import WIDTH

MAX_LENGTH = 30


def criteria():
    return {
        "min_reference_pairs": REFERENCE_PAIRS.value(),
        "min_read_depth": READ_DEPTH.value(),
        "min_reads_per_direction": DIRECTION.value(),
        "min_mapping_quality": 20,
        "max_low_or_unknown_mapping_reads": 0,
        "min_base_quality": 20,
        "min_allele_and_boundary_phred": 30,
        "flank_bases": WIDTH,
        "max_allele_bases": MAX_LENGTH,
    }


def assess_observations(allele, panel, points, *, ploidy):
    """Apply the same gates to one library across the entire reference span."""
    chrom, pos, ref, alt = allele
    result = {"ploidy": ploidy}
    def status(state, reason):
        return dict(result, state=state, reason=reason)

    if (not ref or not alt or ref == alt or max(len(ref), len(alt)) > MAX_LENGTH
            or not set(ref + alt) <= set("ACGT")):
        return status("specialized_analysis_required", "outside_short_allele_scope")
    if len(points) != len(ref) or not all(
        p and p["pos"] == pos + i and p["reference"] == ref[i] for i, p in enumerate(points)
    ):
        return status("insufficient_evidence", "incomplete_or_mismatched_span")

    strands = [p["base_counts_forward_reverse"].get(base, [0, 0]) for base, p in zip(ref, points)]
    result.update(
        minimum_depth=min(p["q20_depth"] for p in points),
        minimum_forward_reference=min(f for f, _ in strands),
        minimum_reverse_reference=min(r for _, r in strands),
        maximum_low_mapping_quality=max(p["low_or_unknown_mapping_quality"] for p in points),
        maximum_other_bases=max(p["q20_depth"] - sum(count) for p, count in zip(points, strands)),
        maximum_insertions=max(p["insertion_starts"] for p in points),
        maximum_deletions=max(p["deleted_bases"] for p in points),
    )
    if any(p["saturated"] for p in points):
        return status("insufficient_evidence", "saturated_channel")
    snv = len(ref) == len(alt) == 1
    if snv:
        result["alternate_reads"] = sum(points[0]["base_counts_forward_reverse"].get(alt, []))
    if chrom.removeprefix("chr") in {"M", "MT"}:
        if snv and result["minimum_depth"]:
            result["observed_alternate_fraction"] = result["alternate_reads"] / result["minimum_depth"]
        return status("specialized_analysis_required", "mitochondrial_heteroplasmy")
    if panel.get("alternate_pairs") or result.get("alternate_reads"):
        return status("alternate_evidence", "target_sequence_observed")
    if panel.get("other_pairs") or panel.get("ambiguous_pairs") or any(
        result[k] for k in ("maximum_other_bases", "maximum_insertions", "maximum_deletions")
    ):
        return status("conflicting_evidence", "other_sequence_or_indel")
    # The excluded reads may all carry the other allele (allelic dropout).
    if result["maximum_low_mapping_quality"]:
        return status("insufficient_evidence", "ambiguous_mapping")
    if ploidy not in (1, 2):
        return status("insufficient_evidence", "unresolved_ploidy")
    if panel.get("state") != "observed":
        return status("insufficient_evidence", panel.get("state", "missing_target"))
    if (panel.get("reference_pairs") or 0) < REFERENCE_PAIRS.value():
        return status("insufficient_evidence", "insufficient_reference_pairs")
    if result["minimum_depth"] < READ_DEPTH.value():
        return status("insufficient_evidence", "insufficient_site_depth")
    if min(result["minimum_forward_reference"], result["minimum_reverse_reference"]) < DIRECTION.value():
        return status("insufficient_evidence", "insufficient_bidirectional_support")
    if not snv:
        return status("local_sequence_supported", "requires_spanning_fragments")
    return status("reference_supported", "concordant_reference_snv")
