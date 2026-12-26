"""Reconcile complete calls for one sample and one VCF anchor."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .observations import is_non_ref_placeholder


@dataclass(frozen=True)
class AnchorCall:
    bases: tuple[str, ...]
    ref: str | None
    alts: tuple[str, ...]
    phase_set: str | None


def phase_set(genotype: str, sample: dict[str, str]) -> str | None:
    """Compare copy positions only for fully phased calls in one phase set."""
    copies = genotype[1:] if genotype.startswith(("/", "|")) else genotype
    if "|" not in copies or "/" in copies:
        return None
    # VCF defines one implicit phase set within a sample without FORMAT/PS.
    # An explicitly missing PS cannot link observations.
    value = sample.get("PS", "")
    return None if value == "." else value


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
        if call.phase_set is not None and phased.setdefault(call.phase_set, bases) != bases:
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
    positions: dict[tuple[str, str], tuple[int, ...]] = {}
    occupied: dict[tuple[str, int], str] = {}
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
            if call.phase_set is None or not counts[alt]:
                continue
            slots = tuple(i for i, allele in enumerate(call.bases) if allele == alt)
            if positions.setdefault((call.phase_set, alt), slots) != slots:
                return None
            for slot in slots:
                if occupied.setdefault((call.phase_set, slot), alt) != alt:
                    return None
    if complete is not None:
        return complete if all(complete.count(alt) == n for alt, n in dosage.items()) else None
    remaining = ploidy - sum(dosage.values())
    if remaining < 0 or not ref:
        return None
    return tuple(sorted([ref] * remaining + list(Counter(dosage).elements())))
