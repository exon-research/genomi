"""Index projections for batched score terms and phase-aware interval checks."""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
import json
import sqlite3
from typing import Any

from ..coordinates import chromosome_aliases
from .intervals import panel_span_join
from .record_kinds import RECORD_KIND_REFERENCE_BLOCK, RECORD_KIND_VARIANT_CALL
from .reference_quality import BlockPolicy, mark_reference_quality
from .sample_fields import sample_metrics
from .vcf import parse_sample

JsonObject = dict[str, Any]

_RECORD_COLUMNS = (
    "r.chrom, r.pos, r.end, r.ref, r.alt, r.filter, r.format, r.genotype, r.depth, "
    "r.record_kind, r.observed_alleles, r.offset, r.sample_index, "
    "r.genotype_quality"
)
_MINIMAL_COLUMNS = (
    _RECORD_COLUMNS + ", case when instr(r.format, 'FT') or (:blocks and r.genotype_quality = 0) "
    "or (r.depth is null and instr(r.format, 'MIN_DP')) "
    "or (instr(r.genotype, '|') and instr(r.format, 'PS')) "
    "then r.sample end as filtered_sample"
)


def fetch_panel_records(
    connection: sqlite3.Connection,
    sites: list[tuple[str, int]],
    blocks: BlockPolicy,
) -> dict[tuple[str, int], list[JsonObject]]:
    connection.execute("drop table if exists _agi_dosage_sites")
    connection.execute("create temp table _agi_dosage_sites (chrom text not null, pos integer not null)")
    try:
        connection.executemany("insert into _agi_dosage_sites(chrom, pos) values (?, ?)", sites)

        decode = lru_cache(maxsize=128)(_observed_alleles)
        records_by_key: dict[tuple[str, int], list[JsonObject]] = {}
        seen_keys: set[tuple[str, int, int, int]] = set()

        # Drive exact seeks from the panel. SQLite otherwise scans the whole
        # callset to probe the temporary index even for a handful of sites.
        point_rows = connection.execute(
            f"""
            select {_MINIMAL_COLUMNS}
            from _agi_dosage_sites s
            cross join records r on r.chrom = s.chrom and r.pos = s.pos
            order by r.chrom_sort, r.pos, r.offset, r.sample_index
            """, {"blocks": blocks.enabled},
        )
        for row in point_rows:
            chrom = str(row["chrom"])
            pos = int(row["pos"])
            offset = int(row["offset"])
            sample_index = int(row["sample_index"] or 0)
            dedupe_key = (chrom, pos, offset, sample_index)
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)
            records_by_key.setdefault((chrom, pos), []).append(_row_to_record_dict(row, blocks, decode))

        # Interior deletions and no-calls both mask reference inference.
        span_rows = connection.execute(
            f"""
            select s.chrom as query_chrom, s.pos as query_pos, {_MINIMAL_COLUMNS}
            {panel_span_join(connection, "_agi_dosage_sites", len(sites))}
            order by r.pos desc, r.offset, r.sample_index
            """, {"blocks": blocks.enabled},
        )
        for row in span_rows:
            query_chrom = str(row["query_chrom"])
            query_pos = int(row["query_pos"])
            offset = int(row["offset"])
            sample_index = int(row["sample_index"] or 0)
            dedupe_key = (query_chrom, query_pos, offset, sample_index)
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)
            records_by_key.setdefault((query_chrom, query_pos), []).append(_row_to_record_dict(row[2:], blocks, decode))

        return records_by_key
    finally:
        connection.execute("drop table if exists _agi_dosage_sites")


def _row_to_record_dict(
    row: sqlite3.Row | tuple, sequencing_blocks: BlockPolicy, decode: Callable[[str | None], tuple[str, ...]],
) -> JsonObject:
    (chrom, pos, end, ref, alt, site_filter, fmt, gt, depth, kind, observed, offset, sample_index,
     quality, sample) = row
    alt = "" if alt == "." else str(alt or "")
    record = {
        "chrom": chrom,
        "pos": int(pos),
        "end": int(end),
        "ref": ref,
        "alt": alt,
        "alts": alt.split(",") if alt else [],
        "filter": site_filter,
        "sample": parse_sample(fmt, sample) if sample else None,
        "format": fmt,
        "genotype": gt,
        "depth": depth,
        "genotype_quality": quality,
        "record_kind": kind,
        "observed_alleles": list(decode(observed)),
        "offset": int(offset),
        "sample_index": int(sample_index or 0),
    }
    if record["depth"] is None and "MIN_DP" in (record["sample"] or {}):
        _, record["depth"], _ = sample_metrics(
            fmt, sample, allele_count=1 + len(record["alts"]),
        )
    if sequencing_blocks.applies(offset) and record["record_kind"] == RECORD_KIND_REFERENCE_BLOCK and record["genotype_quality"] == 0:
        mark_reference_quality(record)
    return record


def span_anchors(
    connection: sqlite3.Connection, chrom: str, pos: int, end: int,
    blocks: BlockPolicy, *, limit: int,
) -> list[JsonObject]:
    aliases = chromosome_aliases(chrom)
    marks = ",".join("?" for _ in aliases)
    # Read the original anchor and any additional FORMAT fields such as LEN.
    rows = connection.execute(
        f"select {_RECORD_COLUMNS}, r.sample as filtered_sample from records r "
        f"where r.chrom in ({marks}) and r.pos between ? and ? limit ?",
        (*aliases, pos, end, limit),
    )
    span = [_row_to_record_dict(row, blocks, _observed_alleles) for row in rows]
    for row in span:
        row["is_variant"] = row["record_kind"] == RECORD_KIND_VARIANT_CALL
    return span


def _observed_alleles(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    try:
        parsed = json.loads(str(value))
    except (TypeError, json.JSONDecodeError):
        return ()
    return tuple(str(item) for item in parsed) if isinstance(parsed, list) else ()
