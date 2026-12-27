"""Reconcile complete calls for one sample and one VCF anchor."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .observations import is_non_ref_placeholder


# A PS applies to ordered positions. A PSL names individual copies and has
# its own namespace. Missing entries carry no alignment between calls.
Copy = tuple[str, str, int]
Phase = tuple[Copy | None, ...]


@dataclass(frozen=True)
class AnchorCall:
    bases: tuple[str, ...]
    ref: str | None
    alts: tuple[str, ...]
    phase: Phase | None


def phase_links(genotype: str, sample: dict[str, str]) -> Phase | None:
    """Return only copy identities comparable within this sample and contig.

    VCF 4.5 sections GT, PS and PSL. This is a local consistency check.
    It does not traverse a derivative chromosome or infer phase.
    """
    if "|" not in genotype:
        return None
    leading = genotype.startswith(("/", "|"))
    gt = genotype[1:] if leading else genotype
    ps = sample.get("PS")
    psl = sample.get("PSL", "")
    if psl.strip(".,"):
        names = psl.split(",")
        # PS and PSL are mutually exclusive. Repeated labels and PSO may
        # describe a rearrangement rather than matching copies at an anchor.
        if ps not in (None, "", ".") or sample.get("PSO", ".").strip(".,"):
            return None
        signs = [c for c in gt if c in "/|"]
        if len(names) != 1 + len(signs):
            return None
        first = genotype[0] if leading else ("/" if "/" in gt else "|")
        links = []
        used = set()
        for sign, name in zip([first, *signs], names, strict=True):
            if name in ("", "."):
                links.append(None)
                continue
            if sign != "|" or name in used:
                return None
            used.add(name)
            links.append(("PSL", name, 0))
        return tuple(links)
    if "/" in genotype or "|" not in gt:
        return None
    if ps is None:
        # FORMAT with a truncated sample value is different from an
        # implicit phase set in a record without PS/PSL fields.
        if "PSL" in sample:
            return None
        ps = ""
    else:
        value = ps.removeprefix("+")
        if not value.isascii() or not value.isdecimal():
            return None
        ps = value.lstrip("0") or "0"
        if len(ps) > 10 or int(ps) > 2**31 - 1:
            return None
    return tuple(("PS", ps, slot) for slot in range(1 + gt.count("|")))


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
    seen: dict[tuple[Copy, str], bool] = {}
    occupied: dict[Copy, str] = {}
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
            if not call.phase or not counts[alt]:
                continue
            for copy, base in zip(call.phase, call.bases, strict=True):
                if copy is None:
                    continue
                present = base == alt
                if seen.setdefault((copy, alt), present) != present:
                    return None
                if present and occupied.setdefault(copy, alt) != alt:
                    return None
    if complete is not None:
        return complete if all(complete.count(alt) == n for alt, n in dosage.items()) else None
    remaining = ploidy - sum(dosage.values())
    if remaining < 0 or not ref:
        return None
    return tuple(sorted([ref] * remaining + list(Counter(dosage).elements())))
