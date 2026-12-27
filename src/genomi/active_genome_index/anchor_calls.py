"""Reconcile complete calls for one sample and one VCF anchor."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .observations import is_non_ref_placeholder
from .phase_sets import Phase, constrained_copies


@dataclass(frozen=True)
class AnchorCall:
    bases: tuple[str, ...]
    ref: str | None
    alts: tuple[str, ...]
    phase: Phase | None


def calls_conflict(calls: list[AnchorCall]) -> bool:
    """Compare GTs at one anchor without treating matching padding as a conflict.

    When REF lengths differ, require identical whole genotypes after extending
    each carried allele with known unchanged bases. This check cannot supply
    a merged genotype or infer phase, and never fills unsequenced bases.
    """
    if reconcile_calls(calls) is not None:
        return False
    refs = {call.ref for call in calls if call.ref}
    if len(refs) < 2:
        return True
    ref = max(refs, key=len)
    if set(ref) - set("ACGT"):
        return True
    expected = None
    phased = {}
    for call in calls:
        if not call.ref or not ref.startswith(call.ref) or not call.bases:
            return True
        suffix = ref[len(call.ref):]
        if any(not base or set(base) - set("ACGT") for base in call.bases):
            return True
        bases = tuple(base + suffix for base in call.bases)
        if call.phase:
            for copy, base in zip(call.phase, bases, strict=True):
                if copy is not None and phased.setdefault(copy, base) != base:
                    return True
        genotype = sorted(bases)
        if expected is not None and expected != genotype:
            return True
        expected = genotype
    return False


def reconcile_calls(calls: list[AnchorCall]) -> tuple[str, ...] | None:
    """Return the unphased genotype, or abstain on incompatible observations.

    Splitting a multiallelic GT can encode another ALT as zero. Each split
    row constrains copies of all its *listed* alleles, including zero. Rows
    sharing an ALT cannot add its copies twice. Arrays and reference blocks
    without a specific ALT observe the whole genotype.
    """
    ploidy = len(calls[0].bases)
    refs = {call.ref for call in calls if call.ref}
    if len(refs) > 1:
        return None
    ref = next(iter(refs), None)
    complete = None
    dosage: dict[str, int] = {}
    for call in calls:
        if len(call.bases) != ploidy:
            return None
        declared = {alt for alt in call.alts if alt != "." and not is_non_ref_placeholder(alt)}
        if not call.ref or not declared:
            genotype = tuple(sorted(call.bases))
            if complete is not None and complete != genotype:
                return None
            complete = genotype
            continue
        counts = Counter(call.bases)
        for alt in declared:
            if dosage.setdefault(alt, counts[alt]) != counts[alt]:
                return None
    if complete is not None:
        if any(complete.count(alt) != n for alt, n in dosage.items()):
            return None
        genotype = complete
    else:
        remaining = ploidy - sum(dosage.values())
        if remaining < 0 or not ref:
            return None
        genotype = tuple(sorted([ref] * remaining + list(Counter(dosage).elements())))
    if len(calls) > 1 and constrained_copies(calls, genotype) is None:
        return None
    return genotype
