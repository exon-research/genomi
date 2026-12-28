"""Lossless on-disk encoding for the personal AVI table.

SQLite BLOB affinity preserves the type of each value. Integers encode
exact fixed-point scores and frequent call strings. Other values retain
their original REAL or TEXT storage. Virtual columns expose ordinary
scores and calls to every reader and to the high-impact index.
"""

from __future__ import annotations

import sqlite3


_COLUMNS = (
    "chrom_code", "pos", "allele_code", "raw_score", "phred", "flags", "depth",
    "genotype_quality", "genotype", "filter", "observation_count",
)
_CREATE = """
    create table allele_predictions (
        chrom_code integer not null,
        pos integer not null,
        allele_code integer not null,
        raw_value blob not null,
        phred_value blob not null,
        flags integer not null,
        depth integer,
        genotype_quality integer,
        genotype_value blob,
        filter_value blob,
        observation_count integer not null default 1,
        genotype_filter text, repeated_calls text,
        raw_score real as (case typeof(raw_value) when 'integer' then raw_value / 100000.0 else raw_value end),
        phred real as (case typeof(phred_value) when 'integer' then phred_value / 100000.0 else phred_value end),
        genotype text as (case genotype_value when 0 then '0/1' when 1 then '1/1'
                           when 2 then '0|1' when 3 then '1|0' when 4 then '1|1' else genotype_value end),
        filter text as (case filter_value when 0 then 'PASS' when 1 then '.' else filter_value end),
        primary key (chrom_code, pos, allele_code)
    ) without rowid
"""


def _encode_score(name: str) -> str:
    scaled = f"cast(round({name} * 100000.0) as integer)"
    return f"case when {scaled} / 100000.0 = {name} then {scaled} else cast({name} as real) end"


def _insert(*, observed: bool) -> str:
    fields = ", genotype_filter, repeated_calls" if observed else ""
    return f"""
    insert into allele_predictions (
        chrom_code, pos, allele_code, raw_value, phred_value,
        flags, depth, genotype_quality, genotype_value, filter_value, observation_count{fields}
    )
    select chrom_code, pos, allele_code, {_encode_score("raw_score")}, {_encode_score("phred")},
           flags, depth, genotype_quality,
           case genotype when '0/1' then 0 when '1/1' then 1 when '0|1' then 2
                         when '1|0' then 3 when '1|1' then 4 else genotype end,
           case filter when 'PASS' then 0 when '.' then 1 else filter end, observation_count{fields}
    from
"""


_INSERT = _insert(observed=False)
_CURRENT = (*_COLUMNS, "genotype_filter", "repeated_calls")
INSERT_ROW = _insert(observed=True) + "(select " + ", ".join(f"? as {name}" for name in _CURRENT) + ")"


def ensure_table(connection: sqlite3.Connection) -> bool:
    """Repack a populated flat table under a write transaction, checking each decoded row."""
    columns = [row[1] for row in connection.execute("pragma table_info(allele_predictions)")]
    if not columns:
        connection.execute(_CREATE)
        return False
    if "raw_value" in columns:
        for field in ("genotype_filter", "repeated_calls"):
            if field not in columns:
                connection.execute(f"alter table allele_predictions add column {field} text")
        return False
    if tuple(columns) != _COLUMNS:
        raise ValueError("Unrecognized personal prediction table")

    connection.execute("alter table allele_predictions rename to original_predictions")
    connection.execute(_CREATE)
    connection.execute(_INSERT + " original_predictions")
    # Both tables have the same unique key. INSERT above emits one row per
    # original and aborts on duplicate keys. Compare NULLs exactly as well.
    different = " or ".join(f"a.{name} is not b.{name}" for name in _COLUMNS)
    mismatch = connection.execute(f"""
        select 1 from original_predictions a left join allele_predictions b
        using (chrom_code, pos, allele_code) where {different} limit 1
    """).fetchone()
    if mismatch:
        raise ValueError("Personal prediction verification failed")
    connection.execute("drop table original_predictions")
    return True
