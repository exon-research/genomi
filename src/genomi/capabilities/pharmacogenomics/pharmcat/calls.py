"""One definition of a reportable PharmCAT result across evidence consumers."""

from __future__ import annotations

import math
from collections.abc import Iterator
from typing import Any

from ._common import JsonObject, _as_dicts, _as_list

# A result such as an indeterminate phenotype can be genuine. A placeholder
# for a missing call is not a measurement. A numeric activity score of 0 is.
_EMPTY = frozenset(
    (
        "",
        ".",
        "-",
        "?",
        "n/a",
        "na",
        "none",
        "null",
        "nan",
        "unknown",
        "no result",
        "no call",
        "not called",
        "not available",
        "not reported",
    )
)


def value(item: Any) -> Any:
    if isinstance(item, bool) or not isinstance(item, (str, int, float)):
        return None
    if isinstance(item, float) and not math.isfinite(item):
        return None
    if isinstance(item, str):
        item = " ".join(item.split())
        if item.casefold() in _EMPTY:
            return None
    return item


def call_label(item: Any) -> str | None:
    """Only return a complete label. A single called allele can be haploid."""
    label = value(item)
    if not isinstance(label, str):
        return None
    alleles = label.casefold().replace("n/a", "unknown").replace("|", "/").split("/")
    if any(value(allele) is None for allele in alleles):
        return None
    return label


def first_value(*items: Any) -> Any:
    return next((v for item in items if (v := value(item)) is not None), None)


def call_fields(row: JsonObject) -> tuple[str | None, Any, Any]:
    return (
        call_label(row.get("Source Diplotype")) or call_label(row.get("Recommendation Lookup Diplotype")),
        first_value(row.get("Phenotype"), row.get("Recommendation Lookup Phenotype")),
        first_value(row.get("Activity Score"), row.get("Recommendation Lookup Activity Score")),
    )


def match_results(record: JsonObject) -> list[JsonObject]:
    return [d for d in _as_dicts(record.get("diplotypes")) if call_label(d.get("name"))]


def phenotype_results(record: JsonObject, key: str) -> Iterator[JsonObject]:
    if str(record.get("call_source") or "").strip().upper() == "NONE":
        return
    for d in _as_dicts(record.get(key)):
        label = call_label(d.get("label"))
        phenotypes = [str(v) for item in _as_list(d.get("phenotypes")) if (v := value(item)) is not None]
        score = value(d.get("activity_score"))
        if label or phenotypes or score is not None:
            yield {**d, "label": label, "phenotypes": phenotypes, "activity_score": score}
