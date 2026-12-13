"""Contig aliases shared by genotype and evidence readers."""


def chromosome_aliases(chrom: str) -> list[str]:
    """Include the original spelling first, without changing assembly or position."""
    value = str(chrom)
    if value in {"M", "MT", "chrM", "chrMT"}:
        return list(dict.fromkeys((value, "MT", "chrM", "M", "chrMT")))
    return [value, value[3:] if value.startswith("chr") else f"chr{value}"]
