"""Coordinate and identifier conventions shared by genotype and evidence readers."""

import re


def is_rsid(value: str) -> bool:
    return re.fullmatch(r"rs[1-9][0-9]*", value) is not None


def chromosome_key(chrom: str) -> str:
    """Identity for grouping aliases on one assembly. Keep the source spelling in observations."""
    bare = chrom.removeprefix("chr")
    # A repeated prefix cannot be an alias for two different named contigs.
    if not bare or bare.startswith("chr"):
        return chrom
    return "MT" if bare == "M" else bare


def chromosome_aliases(chrom: str) -> list[str]:
    """Include the original spelling first, without changing assembly or position."""
    value = str(chrom)
    key = chromosome_key(value)
    if not key or key.startswith("chr"):
        return [value]
    if key == "MT":
        return list(dict.fromkeys((value, "MT", "chrM", "M", "chrMT")))
    return [value, key if key != value else f"chr{value}"]


def trim_allele(pos: int, ref: str, alt: str) -> tuple[int, str, str] | None:
    """Remove unchanged sequence from one literal ALT, retaining a VCF anchor.

    Compare suffix before prefix. Never extend or shift into external reference
    sequence, split a complex edit, or use the other alleles in the record.
    """
    if min(len(ref), len(alt)) < 2 or ref == alt or not set(ref + alt) <= set("ACGT"):
        return None
    budget = min(len(ref), len(alt)) - 1
    right = 0
    while right < budget and ref[-1 - right] == alt[-1 - right]:
        right += 1
    left = 0
    while left < budget - right and ref[left] == alt[left]:
        left += 1
    if not (left or right):
        return None
    return pos + left, ref[left:len(ref) - right], alt[left:len(alt) - right]
