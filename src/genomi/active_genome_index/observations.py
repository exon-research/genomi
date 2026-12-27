from __future__ import annotations

import json
import re
from typing import Any

from .record_kinds import (
    RECORD_KIND_NO_CALL,
    RECORD_KIND_REFERENCE_BLOCK,
    RECORD_KIND_VARIANT_CALL,
)

JsonObject = dict[str, Any]


def observed_alleles_from_record(record: JsonObject) -> list[str]:
    """Return called allele bases from AGI-owned observation fields."""
    return _observed_alleles(record.get("observed_alleles"))


def normalize_allele(allele: str) -> str:
    """Normalize sequence case without rewriting symbolic IDs or breakend contigs."""
    return allele.upper() if allele.isalpha() else allele


def normalize_alt(alt: str) -> str:
    if "," not in alt:
        return normalize_allele(alt)
    return ",".join(normalize_allele(value) for value in alt.split(","))


def is_non_ref_placeholder(alt: str) -> bool:
    return alt.strip().upper() in {"<NON_REF>", "<*>"}


def called_indices(genotype: str, alts: list[str] | None) -> list[int]:
    """Decode a complete VCF GT in copy order, or abstain on the entire call.

    VCF 4.5 permits one leading phase indicator. An empty internal allele,
    a missing copy, or an unresolved gVCF placeholder cannot supply a dosage.
    Pass None only for FORMAT-only likelihood indexing without allele names.
    Never discard a copy or renumber the raw ALT vector.
    """
    if alts and len(alts) > 1 and ("" in alts or "." in alts):
        return []
    if genotype in ("0/0", "0|0"):
        return [0, 0]
    if genotype[:1] in ("/", "|"):
        genotype = genotype[1:]
    indices = []
    for token in genotype.replace("|", "/").split("/"):
        if not token.isascii() or not token.isdecimal():
            return []
        significant = token.lstrip("0") or "0"
        if len(significant) > 10:
            return []
        index = int(significant)
        if index and alts is not None:
            if index > len(alts):
                return []
            allele = alts[index - 1]
            if allele in ("", ".") or is_non_ref_placeholder(allele):
                return []
        indices.append(index)
    return indices


def vcf_call(ref: str, alt: str, genotype: str | None) -> tuple[str, list[str]]:
    """Classify and materialize one sample from the same validated indices."""
    alts = alt.split(",") if alt and alt != "." else []
    indices = called_indices(genotype or "", alts)
    if not indices or not ref or ref == ".":
        return RECORD_KIND_NO_CALL, []
    ref = ref.upper()
    if not any(indices):
        return RECORD_KIND_REFERENCE_BLOCK, [ref] * len(indices)
    return RECORD_KIND_VARIANT_CALL, [
        normalize_allele(alts[i - 1]) if i else ref for i in indices
    ]


def observed_alleles_from_vcf_genotype(
    ref: object, alt: object, genotype: object
) -> list[str]:
    """Return called alleles from a raw VCF row in sample order."""
    return vcf_call(str(ref or ""), str(alt or ""), str(genotype or ""))[1]


def format_observed_genotype(genotype: str, bases: list[str]) -> str | None:
    """Preserve each VCF phase separator, including an initial one."""
    if not bases:
        return None
    if (
        not genotype
        or (not genotype.startswith("/") and "|" not in genotype)
        or not any(c.isdigit() for c in genotype)
    ):
        return "/".join(bases)
    copies = iter(bases)
    return re.sub(r"[0-9]+", lambda _: next(copies), genotype)


def _observed_alleles(value: Any) -> list[str]:
    raw = value
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    if not isinstance(raw, (list, tuple)):
        return []
    return [normalize_allele(str(base).strip()) for base in raw if str(base).strip()]
