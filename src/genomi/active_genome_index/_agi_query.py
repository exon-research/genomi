from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..coordinates import chromosome_aliases, is_rsid
from ._agi_readiness import ensure_active_genome_index_complete
from ._agi_schema import connect_existing_readonly
from .agi_bounds import evidence_exclusion, read_agi_bounds
from .agi_info import InfoReader
from .coordinate_build import ContigBounds
from .event_masks import EventMasks
from .filtering import passing_call_sql
from .intervals import covering_sql
from .observations import normalize_allele
from .reference_quality import BlockPolicy, block_policy, mark_reference_quality
from .reference_coverage import reference_segments
from .vcf import parse_info, parse_sample


def query_rsid(agi_path: str | Path, rsid: str, *, limit: int = 50) -> list[dict[str, Any]]:
    return query_rsid_filtered(agi_path, rsid, limit=limit, pass_only=False)

def query_rsid_filtered(
    agi_path: str | Path,
    rsid: str,
    *,
    limit: int = 50,
    pass_only: bool = False,
) -> list[dict[str, Any]]:
    ensure_active_genome_index_complete(agi_path)
    with connect_existing_readonly(Path(agi_path)) as connection:
        return read_anchors(connection, [rsid], limit=limit, pass_only=pass_only)[0]


def _id_spellings(label: str) -> tuple[str, ...]:
    """Use the rsID index with every prefix case, keeping local IDs case-sensitive."""
    if is_rsid(label.lower()):
        return tuple(prefix + label[2:] for prefix in ("rs", "Rs", "rS", "RS"))
    return (label,)


def read_anchors(
    connection: sqlite3.Connection,
    targets: Sequence[str | tuple[str, int]],
    *,
    limit: int,
    pass_only: bool,
) -> list[list[dict[str, Any]]]:
    """Look up all anchors on one connection, without expanding spans."""
    if limit < 1:
        return [[] for _ in targets]
    suffix = f" and {passing_call_sql(connection)}" if pass_only else ""
    # Unary + keeps SQLite from replanning the batch on each LIMIT binding.
    suffix += " order by chrom_sort, pos, offset, sample_index limit +?"
    spellings = {key: _id_spellings(key) for key in targets if isinstance(key, str)}
    identifiers = {label: [label] for labels in spellings.values() for label in labels}
    if identifiers:
        # Read the small partial index once per batch. Preserve the source ID
        # column on returned rows and apply each limit after combining matches.
        for (value,) in connection.execute(
            "select distinct rsid from records where rsid is not null and instr(rsid, ';') > 0"
        ):
            for label in set(value.split(";")).intersection(identifiers):
                identifiers[label].append(value)
    decode = InfoReader(connection)
    sequencing_blocks = block_policy(connection)
    output = []
    for target in targets:
        if isinstance(target, str):
            labels = list(dict.fromkeys(value for label in spellings[target] for value in identifiers[label]))
            where = f"rsid in ({','.join('?' for _ in labels)})"
            params = (*labels, limit)
        else:
            chrom, pos = target
            aliases = chromosome_aliases(chrom)
            where = f"chrom in ({','.join('?' for _ in aliases)}) and pos = ?"
            params = (*aliases, pos, limit)
        rows = connection.execute("select * from records where " + where + suffix, params)
        output.append([_index_record_to_dict(row, decode, sequencing_blocks) for row in rows])
    return output


def read_interval_variants(
    connection: sqlite3.Connection,
    intervals: Sequence[tuple[str, int, int]],
    *,
    skip: int,
    limit: int,
) -> list[dict[str, Any]]:
    """Page distinct passing variant calls over the union of genomic intervals."""
    if not intervals or limit <= 0:
        return []
    if skip < 0:
        raise ValueError("Expected a nonnegative skip count")
    # Only the union matters for a page. Scan shared anchors once per spelling.
    targets: list[tuple[str, int, int]] = []
    for alias, lo, hi in sorted(
        (alias, start, end)
        for chrom, start, end in intervals
        for alias in chromosome_aliases(chrom)
    ):
        if targets and targets[-1][0] == alias and lo <= targets[-1][2] and lo <= hi:
            _, start, end = targets[-1]
            targets[-1] = (alias, start, max(end, hi))
        else:
            targets.append((alias, lo, hi))
    marks = ",".join("(?, ?, ?)" for _ in targets)
    args = [value for target in targets for value in target]
    # Scan only the covering chromosome index for overlaps, including calls
    # anchored before an interval. Resolve each matching record just once.
    sql = f"""
        with targets(contig, lo, hi) as (values {marks}),
        hits(id) as (
            select r.rowid from targets t
            cross join records r indexed by records_region_idx
            where r.chrom=t.contig and r.pos between t.lo and t.hi
            union
            select r.rowid from targets t
            cross join records r indexed by records_span_idx
            where r.chrom=t.contig and {covering_sql("t.lo")}
        ),
        page as (
            select min(r.rowid) as chosen from hits h cross join records r
            where r.rowid=h.id and r.is_variant=1 and {passing_call_sql(connection, "r")}
            group by r.chrom, r.pos, r.end, r.rsid, r.ref, r.alt, r.sample_index, r.genotype, r.filter
        )
        select r.* from page p cross join records r where r.rowid=p.chosen
        order by r.chrom_sort, r.pos, r.end, r.ref, r.alt, r.sample_index, r.offset, r.rowid
        limit ? offset ?
    """
    decode = InfoReader(connection)
    rows = connection.execute(sql, [*args, limit, skip])
    return [_index_record_to_dict(row, decode) for row in rows]


def query_variant(
    agi_path: str | Path,
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    *,
    limit: int = 50,
    pass_only: bool = False,
) -> list[dict[str, Any]]:
    if not alt or "," in alt or limit < 1:
        return []
    ensure_active_genome_index_complete(agi_path)
    chrom_values = chromosome_aliases(chrom)
    marks = ", ".join("?" for _ in chrom_values)
    # Match a complete token in the original ALT at this exact position.
    with connect_existing_readonly(agi_path) as connection:
        decode = InfoReader(connection)
        passing = f" and {passing_call_sql(connection)}" if pass_only else ""
        rows = connection.execute(
            f"""
            select * from records indexed by records_region_idx
            where chrom in ({marks}) and pos = ? and ref = ? and is_variant = 1
              and instr(',' || alt || ',', ',' || ? || ',') > 0 {passing}
            order by chrom_sort, pos, offset, sample_index limit ?
            """,
            (*chrom_values, pos, normalize_allele(ref), normalize_allele(alt), limit),
        )
        return [_index_record_to_dict(row, decode) for row in rows]


def query_region(
    agi_path: str | Path,
    chrom: str,
    start: int,
    end: int,
    *,
    variants_only: bool = False,
    pass_only: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    ensure_active_genome_index_complete(agi_path)
    with connect_existing_readonly(agi_path) as connection:
        return read_region(
            connection, chrom, start, end, variants_only=variants_only, pass_only=pass_only,
            limit=limit, sequencing_blocks=block_policy(connection),
        )


def read_region(
    connection: sqlite3.Connection,
    chrom: str,
    start: int,
    end: int,
    *,
    variants_only: bool,
    pass_only: bool,
    limit: int,
    sequencing_blocks: BlockPolicy,
    sample_index: int | None = None,
) -> list[dict[str, Any]]:
    """Return overlapping rows, optionally restricting both spans and anchors to one sample."""
    if limit < 1 or start > end:
        return []
    if start < -(2**63) or end >= 2**63:
        raise ValueError("Region coordinates exceed the index integer range.")
    aliases = {f"chrom{i}": name for i, name in enumerate(chromosome_aliases(chrom))}
    marks = ", ".join(f":{key}" for key in aliases)
    where = f"r.chrom in ({marks})"
    if sample_index is not None:
        where += " and r.sample_index = :sample_index"
    if variants_only:
        where += " and r.is_variant = 1"
    if pass_only:
        where += f" and {passing_call_sql(connection, 'r')}"
    # Earlier spans and anchors within the interval are disjoint. A point
    # read prioritizes the anchor, then the nearest covering spans, before
    # restoring genomic order. A range pages in genomic order throughout.
    # As in read_anchors, keep the changing LIMIT out of SQLite's plan.
    order = "pos desc" if start == end else "chrom_sort, pos"
    sql = f"""
        with hits as (
            select r.* from records r indexed by records_region_idx
            where {where} and r.pos between :lo and :hi
            union all
            select r.* from records r indexed by records_span_idx
            where {where} and {covering_sql(":lo")}
        )
        select * from hits order by {order}, offset, sample_index limit +:limit
    """
    rows = connection.execute(sql, dict(aliases, lo=start, hi=end, limit=limit, sample_index=sample_index))
    decode = InfoReader(connection)
    records = [_index_record_to_dict(row, decode, sequencing_blocks) for row in rows]
    if start == end:
        records.sort(key=lambda r: (r["pos"], r["offset"], r["sample_index"]))
    return records


def coverage_query(
    agi_path: str | Path,
    chrom: str,
    start: int,
    end: int,
    *,
    limit: int = 200,
    bounds: ContigBounds | None = None,
) -> dict[str, Any]:
    # A hidden deletion or no-call may invalidate the entire first page.
    limit = max(0, limit)
    records = query_region(agi_path, chrom, start, end, variants_only=False, limit=limit + 1)
    truncated = len(records) > limit
    with connect_existing_readonly(agi_path) as connection:
        if bounds is None:
            _, bounds = read_agi_bounds(connection)
        masks = tuple(EventMasks(connection).intersect(chrom, start, end))
    reason = evidence_exclusion(bounds, chrom, start, end, records)
    unresolved = truncated or reason is not None
    merged, _ = reference_segments([] if unresolved else records, start, end, masks=masks)
    covered_bases = sum(segment_end - segment_start + 1 for segment_start, segment_end in merged)
    requested_bases = end - start + 1
    result: dict[str, Any] = {
        "chrom": chrom,
        "start": start,
        "end": end,
        "requested_bases": requested_bases,
        "covered_bases": None if unresolved else covered_bases,
        "covered_fraction": covered_bases / requested_bases if requested_bases and not unresolved else None,
        **({"coverage_state": "out_of_scope_for_input", "reason": reason} if reason else {}),
        "segments": [{"start": left, "end": right} for left, right in merged],
        "records": records[:limit],
        "truncated": truncated,
    }
    # reference_pending is stamped once, centrally, by the dispatch chokepoint
    # (operations.registry.table) for reference-dependent operations — not here,
    # so there is a single source of truth.
    return result

def _index_record_to_dict(row: sqlite3.Row, decode: InfoReader, sequencing_blocks: BlockPolicy | None = None) -> dict[str, Any]:
    ref = None if row["ref"] == "." else row["ref"]
    alt = None if row["alt"] == "." else row["alt"]
    info_genes = _json_list(row["info_genes"]) if _row_has_key(row, "info_genes") else []
    info_raw = decode(row["info"]) if _row_has_key(row, "info") else ""
    format_raw = row["format"] if _row_has_key(row, "format") else ""
    sample_raw = row["sample"] if _row_has_key(row, "sample") else ""
    payload: dict[str, Any] = {
        "chrom": row["chrom"],
        "pos": int(row["pos"]),
        "end": int(row["end"]),
        "id": row["rsid"],
        "rsid": row["rsid"],
        "ref": ref,
        "alt": alt,
        "alts": alt.split(",") if alt else [],
        "qual": None if row["qual"] == "." else row["qual"],
        "filter": row["filter"],
        "is_variant": bool(row["is_variant"]),
        "record_kind": str(row["record_kind"]),
        "observed_alleles": _json_list(row["observed_alleles"]),
        "sample_name": row["sample_name"] if _row_has_key(row, "sample_name") else None,
        "sample_index": _row_sample_index(row),
        "genotype": row["genotype"],
        "depth": row["depth"],
        "genotype_quality": row["genotype_quality"],
        "sample": parse_sample(str(format_raw or ""), str(sample_raw or "")),
        "sample_raw": sample_raw,
        "info": parse_info(str(info_raw or "")),
        "info_raw": info_raw,
        "format": str(format_raw or "").split(":") if format_raw else [],
        "format_raw": format_raw,
        "info_genes": info_genes,
        "variant_key": f"{row['chrom']}:{row['pos']}:{row['ref']}:{row['alt']}",
        "offset": int(row["offset"]),
        "line_length": int(row["line_length"]),
    }
    if sequencing_blocks and sequencing_blocks.applies(row["offset"]):
        mark_reference_quality(payload)
    return payload

def _row_has_key(row: sqlite3.Row, key: str) -> bool:
    return key in row.keys()  # noqa: SIM118 — sqlite3.Row iteration yields values, .keys() yields column names

def _json_list(value: Any) -> list[str]:
    if not value:
        return []
    try:
        parsed = json.loads(str(value))
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def _row_sample_index(row: sqlite3.Row) -> int:
    try:
        return int(row["sample_index"] or 0)
    except (IndexError, KeyError, TypeError, ValueError):
        return 0
