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
