"""Lossless storage for long VCF annotations in the AGI records table."""

from __future__ import annotations

import zlib

from isal import isal_zlib


# SQLite distinguishes plain TEXT from a zlib stream stored as a BLOB. Keep
# small fields on the fast path and cap the maximum size a reader inflates.
_MIN_CHARS = 256
_MAX_BYTES = 1024 * 1024


def pack_agi_info(value: str, cache: dict[str, str | bytes]) -> str | bytes:
    if not _MIN_CHARS <= len(value) <= _MAX_BYTES:
        return value
    cached = cache.get(value)
    if cached is not None:
        return cached
    raw = value.encode("utf-8")
    if len(raw) > _MAX_BYTES:
        return value
    packed = isal_zlib.compress(raw, level=1)
    result = packed if len(packed) < len(raw) else value
    # Repeated annotations are common. Bound extra storage and never share
    # material between batches, index builds or users.
    if len(raw) <= 2048 and len(cache) < 4096:
        cache[value] = result
    return result


def unpack_agi_info(value: str | bytes | None) -> str | None:
    if not isinstance(value, bytes):
        return value
    stream = zlib.decompressobj()
    raw = stream.decompress(value, _MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES or not stream.eof or stream.unused_data:
        raise ValueError("Invalid compressed AGI INFO field")
    return raw.decode("utf-8")
