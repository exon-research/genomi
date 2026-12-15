"""Indexed lossless blocks of positive fragment-depth runs, with 1-based closed coordinates."""

from __future__ import annotations

import heapq
import json
import sqlite3
import zlib
from collections.abc import Iterable, Iterator
from itertools import groupby

from isal import isal_zlib

from ..coordinates import chromosome_aliases

Run = tuple[str, int, int, int]
# Split on run boundaries so even a long uninterrupted interval remains one observation.
_RUNS = 4096
# Three 64-bit varints per run plus room for the indexed block header.
_MAX_BYTES = 128 * 1024
_INVALID = "invalid_agi_depth_block"


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("select 1 from sqlite_master where type='table' and name=?", (name,)).fetchone() is not None


def requires_depth_rebuild(db: sqlite3.Connection) -> bool:
    """Only grouped snapshots containing an obsolete depth track need re-indexing."""
    return _has_table(db, "agi_depth") and db.execute("select 1 from agi_depth limit 1").fetchone() is not None


def _header(member: int, chrom: str, start: int, end: int) -> bytes:
    # Bind the compressed stream to its index entry. A misplaced valid block must fail closed.
    return json.dumps([member, chrom, start, end]).encode() + b"\0"


def _append(buffer: bytearray, value: int) -> None:
    while value >= 128:
        buffer.append((value & 127) | 128)
        value >>= 7
    buffer.append(value)


def _blocks(member: int, runs: Iterable[Run]) -> Iterator[tuple]:
    seen = set()
    for chrom, track in groupby(runs, key=lambda run: run[0].removeprefix("chr")):
        if not chrom or chrom in seen:
            raise ValueError("invalid_depth_contig_order")
        seen.add(chrom)
        previous_end = count = 0
        data = bytearray()
        for _, left, right, depth in track:
            if left <= previous_end or right < left or right >= 1 << 63 or not 0 < depth < 1 << 63:
                raise ValueError("invalid_depth_run")
            if count == 0:
                first = left
                previous_end = first - 1
                previous_depth = 0
            # Encode the uncovered gap, run length and signed change in depth.
            _append(data, left - previous_end - 1)
            _append(data, right - left)
            delta = depth - previous_depth
            _append(data, 2 * delta if delta >= 0 else -2 * delta - 1)
            previous_end, previous_depth = right, depth
            count += 1
            if count == _RUNS:
                yield _pack(member, chrom, first, right, data)
                count = 0
                data.clear()
        if count:
            yield _pack(member, chrom, first, previous_end, data)


def _pack(member: int, chrom: str, start: int, end: int, data: bytearray) -> tuple:
    raw = _header(member, chrom, start, end) + data
    if len(raw) > _MAX_BYTES:
        raise ValueError(_INVALID)
    return member, chrom, start, end, isal_zlib.compress(raw, level=1)


def store_depth(db: sqlite3.Connection, member: int, runs: Iterable[Run]) -> None:
    db.execute("""create table if not exists agi_depth_blocks(
        member integer not null, chrom text not null, pos integer not null, end integer not null,
        payload blob not null, unique(member, chrom, end))""")
    db.executemany("insert into agi_depth_blocks values (?,?,?,?,?)", _blocks(member, runs))


def _read_value(stream: Iterator[int]) -> int:
    value = 0
    for shift in range(0, 64, 7):
        byte = next(stream, None)
        if byte is None:
            break
        value |= (byte & 127) << shift
        if byte < 128:
            return value
    raise ValueError(_INVALID)


def _unpack(member: int, chrom: str, start: int, end: int, payload: bytes) -> list[tuple[int, int, int]]:
    if not isinstance(payload, bytes) or len(payload) > 2 * _MAX_BYTES or not 1 <= start <= end:
        raise ValueError(_INVALID)
    stream = zlib.decompressobj()
    try:
        raw = stream.decompress(payload, _MAX_BYTES + 1)
    except zlib.error as exc:
        raise ValueError(_INVALID) from exc
    header = _header(member, chrom, start, end)
    if len(raw) > _MAX_BYTES or not stream.eof or stream.unused_data or not raw.startswith(header):
        raise ValueError(_INVALID)
    data = iter(raw[len(header):])
    right, depth = start - 1, 0
    runs = []
    while right < end:
        left = right + 1 + _read_value(data)
        right = left + _read_value(data)
        delta = _read_value(data)
        depth += (delta >> 1) ^ -(delta & 1)
        if not 0 < depth < 1 << 63 or right > end or len(runs) == _RUNS or (not runs and left != start):
            raise ValueError(_INVALID)
        runs.append((left, right, depth))
    if next(data, None) is not None:
        raise ValueError(_INVALID)
    return runs


def _track(db: sqlite3.Connection, member: int, chrom: str, start: int, end: int, *, physical: int) -> Iterator[tuple]:
    # Blocks are disjoint and sorted per member and contig. Seek by the right
    # boundary to include a run spanning the query's first position.
    rows = db.execute("""select pos,end,payload from agi_depth_blocks
        where member=? and chrom=? and end>=? order by end""", (physical, chrom, start))
    previous = 0
    for first, last, payload in rows:
        if first > end:
            return
        if first <= previous:
            raise ValueError(_INVALID)
        previous = last
        for left, right, depth in _unpack(physical, chrom, first, last, payload):
            if left > end:
                return
            if right >= start:
                yield left, member, chrom, right, depth


def depth_rows(db: sqlite3.Connection, chrom: str, start: int, end: int, *, aliases=None) -> Iterator[dict]:
    """Merge tracks in original start/member order before clipping. Gaps have no rows."""
    if not _has_table(db, "agi_depth_blocks"):
        if requires_depth_rebuild(db):
            raise ValueError("agi_depth_rebuild_required")
        return
    names = dict.fromkeys(name.removeprefix("chr") for name in chromosome_aliases(chrom))
    members = (db.execute("select member from agi_members where role in ('alignment','reads_1')")
               if _has_table(db, "agi_members") else [(0,)])
    tracks = [_track(db, member, name, start, end, physical=(aliases or {}).get(member, member))
              for (member,) in members for name in names]
    for left, member, name, right, depth in heapq.merge(*tracks):
        yield dict(member=member, chrom=name, pos=max(start, left), end=min(end, right), depth=depth)
