"""Local, reference-only support for uniquely anchored short insertions and deletions.

An observation is conditional on the callset, the allele panel and the projected
track all passing their own gates. No genotype likelihood or phase is implied.
"""

from collections import Counter

from ..runtime.parameters.observations import DIRECTION, REFERENCE_PAIRS
from .paired_windows import WIDTH, reverse


def _mate_hits(bases, scores, before, after, extension):
    """Enumerate *all* anchored placements in both directions, including other lengths."""
    for strand, (seq, quality) in enumerate(((bases, scores), (reverse(bases), scores[::-1]))):
        i = seq.find(before)
        while i >= 0:
            j = i + WIDTH
            end = seq.find(after, j)
            while end >= j:
                if min(quality[j-1:end+1]) >= 63:
                    # The longer haplotype must fit at this start too. At a read
                    # end only the shorter allele may have both anchors visible.
                    space = i if strand else len(seq) - end - WIDTH
                    yield seq[j:end].decode(), strand, space >= extension
                end = seq.find(after, end + 1)
            i = seq.find(before, i + 1)


def spanning_counts(pairs, before, after, ref, alt):
    """Count each fragment once, including when both mates span the target."""
    counts = Counter()
    distinct = set()
    extension = max(0, len(alt) - len(ref))
    for pair in pairs:
        sequences = tuple(pair[m].upper().encode() for m in ("r1", "r2"))
        hits = [
            list(_mate_hits(seq, pair[m + "_quality"].encode(), before, after, extension))
            for seq, m in zip(sequences, ("r1", "r2"), strict=True)
        ]
        seen = {tract for mate in hits for tract, _, _ in mate}
        if not seen:
            continue
        if seen != {ref}:
            counts["alternate" if seen == {alt} else "other"] += 1
            continue
        counts["reference"] += 1
        distinct.add(tuple(sorted(sequences)))
        if any(len(mate) > 1 for mate in hits):
            counts["ambiguous_placement"] += 1
            continue
        strands = {strand for mate in hits for _, strand, fits in mate if fits}
        if strands:
            counts["length_informative"] += 1
        if len(strands) == 1:
            counts["reverse_only" if 1 in strands else "forward_only"] += 1
    fields = ("reference", "alternate", "other", "ambiguous_placement",
              "length_informative", "forward_only", "reverse_only")
    return dict(distinct_sequences=len(distinct), right_base=chr(after[0]),
                **{name: counts[name] for name in fields})


def _limitation(ref, alt, spans):
    short, long = sorted((ref, alt), key=len)
    if len(short) != 1 or not long.startswith(short) or len(long) == 1:
        return "not_simple_anchored_indel"
    if long[-1] == short or long[1] == spans["right_base"]:
        return "shiftable_indel"
    if spans["ambiguous_placement"]:
        return "ambiguous_fragment_placement"
    if spans["distinct_sequences"] != spans["reference"]:
        return "duplicate_fragments"
    if spans["length_informative"] < REFERENCE_PAIRS.value():
        return "insufficient_length_informative_pairs"
    if min(spans["forward_only"], spans["reverse_only"]) < DIRECTION.value():
        return "insufficient_directional_fragments"
    return None


def review_spanning(allele, result, spans, expected_reference_pairs):
    """Reconcile the full panel tally before assigning a local technical genotype."""
    if result["state"] != "local_sequence_supported":
        return result
    result = dict(result, spanning_pairs=spans)
    if spans and (spans["alternate"] or spans["other"]):
        return dict(result, state="conflicting_evidence", reason="discordant_spanning_sequence")
    if (not spans or spans["reference"] != expected_reference_pairs
            or spans["distinct_sequences"] < REFERENCE_PAIRS.value()):
        return dict(result, state="insufficient_evidence", reason="incomplete_spanning_evidence")
    if result["ploidy"] not in (1, 2):
        return dict(result, state="insufficient_evidence", reason="unresolved_ploidy")
    limitation = _limitation(*allele[2:], spans)
    if limitation:
        return dict(result, reason="concordant_spanning_reference", indel_limitation=limitation)
    return dict(result, state="indel_reference_supported", reason="concordant_anchored_indel",
                local_genotype="0" if result["ploidy"] == 1 else "0/0")
