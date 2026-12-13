from __future__ import annotations

import sqlite3
from typing import Any

from .vcf import parse_sample

PASSING_FILTER_VALUES = frozenset({"PASS", "."})


def passing_filter_sql(column: str = "filter") -> str:
    return f"{column} in ('PASS', '.')"


def is_passing_filter(value: Any) -> bool:
    return str(value or "") in PASSING_FILTER_VALUES


def is_passing_call(site_filter: Any, sample: dict[str, Any] | None) -> bool:
    """A failed FORMAT/FT disqualifies one sample even at a passing site."""
    return is_passing_filter(site_filter) and _passing_sample(sample)


def _passing_sample(sample: dict[str, Any] | None) -> bool:
    return is_passing_filter((sample or {}).get("FT") or ".")


def _passing_vcf_sample(fmt: str, sample: str) -> bool:
    return _passing_sample(parse_sample(fmt, sample))


def passing_call_sql(connection: sqlite3.Connection, alias: str = "") -> str:
    """Check FILTER and FORMAT/FT before deduplication and limits.

    SQLite evaluates CASE lazily, so calls without FT never need Python
    parsing or even a read of the sample column.
    """
    connection.create_function("agi_passing_sample", 2, _passing_vcf_sample, deterministic=True)
    prefix = f"{alias}." if alias else ""
    return (
        f"{passing_filter_sql(prefix + 'filter')} and "
        f"case when instr({prefix}format, 'FT') "
        f"then agi_passing_sample({prefix}format, {prefix}sample) else 1 end"
    )
