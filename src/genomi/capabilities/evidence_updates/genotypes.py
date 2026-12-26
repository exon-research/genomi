"""Compare only the sample observations recoverable from both findings."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from ...active_genome_index.observations import normalize_allele
from ..clinvar.carried_classifications import observed_genotypes, unmapped_carried_indices

JsonObject = dict[str, Any]
GENOTYPE_STATES = ("compared", "partial_with_target_dosage", "copy_pattern_only", "untracked")


@dataclass(frozen=True)
class GenotypeComparison:
    state: str
    changed: bool = False
    target_counts: tuple[int, int] | None = None


def compare_genotypes(before: JsonObject, after: JsonObject) -> GenotypeComparison:
    old, new = observed_genotypes(before), observed_genotypes(after)
    if old and new:
        # A single saved observation can reappear alongside other concordant
        # calls. That proves agreement only over the shared measurement.
        different_scope = bool(before.get("observed_genotypes")) != bool(after.get("observed_genotypes"))
        if not different_scope or old == new or set(old).isdisjoint(new):
            return GenotypeComparison("compared", old != new)
    first, prior = _partial_observation(before, old)
    last, current = _partial_observation(after, new)
    if not first or not last:
        return GenotypeComparison("untracked")
    different = first.isdisjoint(last)
    if prior is None or current is None:
        return GenotypeComparison("copy_pattern_only", different)
    return GenotypeComparison("partial_with_target_dosage", different or prior != current, (prior, current))


def _partial_observation(record: JsonObject, observations: list[str]) -> tuple[set[tuple], int | None]:
    if not record.get("alt") or not record.get("ref"):
        return set(), None
    if observations:
        ref, target = normalize_allele(record["ref"]), normalize_allele(record["alt"])
        calls = [(gt, gt.lstrip("/|").replace("|", "/").split("/")) for gt in observations]
        counts = {copies.count(target) for _, copies in calls}
        patterns = {_copy_pattern(gt, copies, ref) for gt, copies in calls}
    else:
        # This record matched a carried ALT. In 1/2 each possible target
        # occurs once. In 1/2/2 the missing key matters even for dosage.
        indices = unmapped_carried_indices(record)
        if not indices:
            return set(), None
        counts = set(Counter(i for i in indices if i).values())
        patterns = {_copy_pattern(record["genotype"], indices, 0)}
    return patterns, counts.pop() if len(counts) == 1 else None


def _copy_pattern(gt: str, copies: list[str] | list[int], ref: str | int) -> tuple:
    """Keep phase, REF copies and multiplicities independent of ALT names or order."""
    if "|" in gt:
        # Give each distinct alternate a local label in observed order.
        # 1|2 and 2|1 can be the same measurement, but 0|2 and 2|0 cannot.
        labels = {ref: 0}
        phase = "".join(char for char in gt if char in "/|")
        return phase, tuple(labels.setdefault(base, len(labels)) for base in copies)
    counts = Counter(copies)
    return "", counts.pop(ref, 0), tuple(sorted(counts.values()))
