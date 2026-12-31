"""Compare condition metadata without inventing per-condition classifications."""

from __future__ import annotations

from typing import Any

JsonObject = dict[str, Any]
IDENTIFIERS = "condition_identifiers"


def _labels(record: JsonObject) -> list[str]:
    return str(record.get("conditions") or "").split("|")


def _groups(record: JsonObject) -> list[tuple[str, ...]]:
    # A pipe separates concepts, a comma separates identifiers for one concept.
    # Keep repeated names and empty positions to preserve their pairing.
    return [
        tuple(sorted(part for part in block.split(",") if part and part != "."))
        for block in str(record.get(IDENTIFIERS) or "").split("|")
    ]


def changed_conditions(before: JsonObject, after: JsonObject) -> list[str]:
    """Return the fields needed to reconstruct either side, ignoring order alone."""
    first, last = _labels(before), _labels(after)
    names_changed = sorted(first) != sorted(last)
    if IDENTIFIERS in before and IDENTIFIERS in after:
        old, new = _groups(before), _groups(after)
        different = sorted(old) != sorted(new)
        # Only compare associations if the fields align. Do not re-pair names
        # by guesswork if a release lists a different number of concepts.
        if (any(old) or any(new)) and len(old) == len(first) and len(new) == len(last):
            different |= sorted(zip(first, old, strict=True)) != sorted(zip(last, new, strict=True))
        if different:
            return ["conditions", IDENTIFIERS] if first != last else [IDENTIFIERS]
    return ["conditions"] if names_changed else []


def identifier_coverage(previous: dict[str, JsonObject], current: dict[str, JsonObject]) -> JsonObject:
    """A missing key in an old saved finding means it never tracked this field."""
    compared = untracked = 0
    for key in previous.keys() & current.keys():
        a, b = previous[key], current[key]
        if IDENTIFIERS not in a or IDENTIFIERS not in b:
            untracked += 1
        elif a[IDENTIFIERS] or b[IDENTIFIERS]:
            compared += 1
    return {"with_identifiers_compared": compared, "untracked": untracked}
