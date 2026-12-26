"""Coordinate and identifier conventions shared by genotype and evidence readers."""

import re


def is_rsid(value: str) -> bool:
    return re.fullmatch(r"rs[1-9][0-9]*", value) is not None


def chromosome_aliases(chrom: str) -> list[str]:
    """Include the original spelling first, without changing assembly or position."""
    value = str(chrom)
    if value in {"M", "MT", "chrM", "chrMT"}:
        return list(dict.fromkeys((value, "MT", "chrM", "M", "chrMT")))
    return [value, value[3:] if value.startswith("chr") else f"chr{value}"]
