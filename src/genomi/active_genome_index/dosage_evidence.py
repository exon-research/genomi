"""Project matched, unresolved and excluded score terms with retained observation provenance."""

from __future__ import annotations

from typing import Any

JsonObject = dict[str, Any]


def sample_record(record: JsonObject) -> JsonObject:
    """Project the indexed call used for this decision, never unrelated FORMAT fields."""
    evidence = {
        key: record[key] for key in (
            "chrom", "pos", "end", "ref", "alt", "genotype", "record_kind",
            "filter", "depth", "genotype_quality", "observed_alleles", "reference_quality_basis",
            "sample_index", "reference_base", "reference_base_source",
        ) if record.get(key) not in (None, "", [])
    }
    for key in ("additional_reference_records", "additional_call_records"):
        if supporting := record.get(key):
            evidence[key] = [sample_record(r) for r in supporting]
    if ft := (record.get("sample") or {}).get("FT"):
        evidence["sample_filter"] = ft
    if record.get("offset") is not None:
        evidence["record_offset"] = record["offset"]
    return evidence


def matched(
    variant: JsonObject,
    *,
    effect_allele_dosage: float,
    ploidy: int,
    record: JsonObject,
    match_type: str,
) -> JsonObject:
    return {
        "status": "matched",
        "variant_index": variant["variant_index"],
        "variant_id": variant.get("variant_id"),
        "rsid": variant.get("rsid"),
        "chrom": variant["chrom"],
        "pos": variant["pos"],
        "effect_allele": str(variant["effect_allele"]).upper(),
        "other_allele": str(variant.get("other_allele") or "").upper() or None,
        "effect_weight": float(variant["effect_weight"]),
        "effect_allele_dosage": effect_allele_dosage,
        "ploidy": ploidy,
        "contribution": effect_allele_dosage * float(variant["effect_weight"]),
        "record": sample_record(record),
        "match_type": match_type,
    }


def missing(variant: JsonObject, reason: str, *, record: JsonObject | None = None) -> JsonObject:
    return _nonmatch("missing", variant, reason, record=record)


def excluded(variant: JsonObject, reason: str, *, record: JsonObject | None = None) -> JsonObject:
    return _nonmatch("excluded", variant, reason, record=record)


def _nonmatch(status: str, variant: JsonObject, reason: str, *, record: JsonObject | None = None) -> JsonObject:
    payload: JsonObject = {
        "status": status,
        "reason": reason,
        "variant_index": variant["variant_index"],
        "variant_id": variant.get("variant_id"),
        "rsid": variant.get("rsid"),
        "chrom": variant["chrom"],
        "pos": variant["pos"],
        "effect_allele": variant["effect_allele"],
        "other_allele": variant.get("other_allele"),
        "effect_weight": float(variant["effect_weight"]),
    }
    if record:
        payload["record"] = sample_record(record)
    return payload
