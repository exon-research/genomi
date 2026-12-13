"""Lossless, independently readable blocks for VCF INFO fields.

A records.info value is either the original text or an integer addressing a
block and slot in this SQLite database. Keep both columns and staging tables
free of SQLite type affinity so even a numeric-looking string stays text.
"""

from __future__ import annotations

import sqlite3
import zlib
from collections.abc import Sequence

from isal import isal_zlib


# Bound both bytes and fields. Scattered reads should not inflate hundreds
# of short annotations to retrieve just one. Large fields stand alone.
_BLOCK_BYTES = 16 * 1024
_MAX_BYTES = 1024 * 1024
_SLOTS = 32


def pack_info(connection: sqlite3.Connection, values: Sequence[str]) -> list[str | int]:
    """Write blocks in the records transaction, avoiding expansion on noisy data."""
    result: list[str | int] = list(values)
    fields: list[bytes] = []
    indices: list[int] = []
    size = 0

    def flush() -> None:
        if not fields:
            return
        packed = isal_zlib.compress(b"\0".join(fields), level=1)
        # Allow for the SQLite row and the per-record integer references.
        if len(packed) + 16 + 8 * len(fields) < size:
            cursor = connection.execute("insert into info_blocks(payload) values (?)", (packed,))
            base = cursor.lastrowid * _SLOTS
            for slot, row in enumerate(indices):
                result[row] = base + slot
        fields.clear()
        indices.clear()

    for index, value in enumerate(values):
        if not value or len(value) < 24 or len(value) > _MAX_BYTES or "\0" in value:
            continue
        raw = value.encode("utf-8")
        if len(raw) > _MAX_BYTES:
            continue
        if size + len(raw) + 1 > _BLOCK_BYTES or len(fields) == _SLOTS:
            flush()
            size = 0
        fields.append(raw)
        indices.append(index)
        size += len(raw) + 1
    flush()
    return result


def merge_info_blocks(connection: sqlite3.Connection, alias: str) -> int:
    """Copy a shard's blocks and return the delta for its integer references."""
    high = connection.execute("select coalesce(max(id), 0) from info_blocks").fetchone()[0]
    connection.execute(
        f"insert into info_blocks select id + ?, payload from {alias}.info_blocks",
        (high,),
    )
    return high * _SLOTS


class InfoReader:
    """Cache only the last decoded block for one query or sequential export."""

    def __init__(self, connection: sqlite3.Connection, *, staged: bool = False):
        self._connection = connection
        self._lookup = (
            "select payload from temp.agi_info_blocks where id = ?"
            if staged else "select payload from main.info_blocks where id = ?"
        )
        self._id = None
        self._fields: list[bytes] = []

    def __call__(self, value: str | int | None) -> str | None:
        if isinstance(value, str) or value is None:
            return value
        if not isinstance(value, int) or value < _SLOTS:
            raise ValueError("Invalid AGI INFO reference")
        block, slot = divmod(value, _SLOTS)
        if block != self._id:
            row = self._connection.execute(self._lookup, (block,)).fetchone()
            if row is None or not isinstance(row[0], bytes) or len(row[0]) > _MAX_BYTES:
                raise ValueError("Missing or invalid AGI INFO block")
            stream = zlib.decompressobj()
            try:
                raw = stream.decompress(row[0], _MAX_BYTES + 1)
            except zlib.error as exc:
                raise ValueError("Invalid compressed AGI INFO block") from exc
            if len(raw) > _MAX_BYTES or not stream.eof or stream.unused_data:
                raise ValueError("Invalid compressed AGI INFO block")
            fields = raw.split(b"\0", _SLOTS)
            if len(fields) > _SLOTS or (len(raw) > _BLOCK_BYTES and len(fields) != 1) or not all(fields):
                raise ValueError("Invalid compressed AGI INFO block")
            self._fields = fields
            self._id = block
        if slot >= len(self._fields):
            raise ValueError("Invalid AGI INFO slot")
        return self._fields[slot].decode("utf-8")
