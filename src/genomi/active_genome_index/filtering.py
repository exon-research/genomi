from __future__ import annotations

from typing import Any

PASSING_FILTER_VALUES = frozenset({"PASS", "."})


def passing_filter_sql(column: str = "filter") -> str:
    return f"{column} in ('PASS', '.')"


def is_passing_filter(value: Any) -> bool:
    return str(value or "") in PASSING_FILTER_VALUES


def is_passing_call(site_filter: Any, sample: dict[str, Any] | None) -> bool:
    """A failed FORMAT/FT disqualifies one sample even at a passing site."""
    genotype_filter = (sample or {}).get("FT")
    return is_passing_filter(site_filter) and (not genotype_filter or is_passing_filter(genotype_filter))
