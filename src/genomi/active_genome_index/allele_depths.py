"""Read allele-specific depths from one exact, unambiguous VCF call."""

from __future__ import annotations

from typing import Any


def depth_vector(value: str | None, expected: int | None) -> list[int] | None:
    """Reject partial, negative and malformed Number=R measurements as a unit."""
    if not value or value == ".":
        return None
    tokens = value.split(",")
    if (expected is not None and len(tokens) != expected) or any(
        not t.isascii() or not t.isdecimal() or len(t) > 10 for t in tokens
    ):
        return None
    depths = list(map(int, tokens))
    return depths if max(depths) <= 2**31 - 1 else None


def allele_depth_evidence(records: list[dict[str, Any]], *, ref: str, alt: str) -> dict[str, Any]:
    """Use FORMAT Number=R order. DP is not the denominator of AD."""
    exact = [r for r in records if r.get("ref") == ref and alt in (r.get("alts") or [])]
    if len(exact) != 1:
        return {}
    record = exact[0]
    alts = record["alts"]
    if len(set(alts)) != len(alts) or ref in alts:
        return {}
    index = alts.index(alt) + 1
    sample = record.get("sample") or {}
    result: dict[str, Any] = {}
    for field in ("AD", "ADALL"):
        if not sample.get(field) or sample[field] == ".":
            continue
        depths = depth_vector(sample[field], len(alts) + 1)
        if depths is None:
            result[field] = {"state": "invalid_allele_depths"}
            continue
        total = sum(depths)
        if not total:
            result[field] = {"state": "zero_total_depth"}
            continue
        result[field] = {"target": depths[index], "total": total, "fraction": depths[index] / total}
    if all("fraction" in result.get(k, {}) for k in ("AD", "ADALL")):
        a, b = result["AD"], result["ADALL"]
        result["AD_minus_ADALL_fraction"] = (a["target"] * b["total"] - b["target"] * a["total"]) / (
            a["total"] * b["total"]
        )
    return result
