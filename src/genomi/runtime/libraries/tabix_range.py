"""Read VCF records at chosen positions from a bgzip+tabix file by byte range.

A public reference panel is tens of gigabytes; a capability that needs a few
hundred of its records should fetch only the compressed blocks that hold them.
This reader parses the tabix index, maps each requested position to the file
range of its 16 kb index window, and reads that range from an HTTP(S) URL or a
local path. It reads records that *start* in a window, which is what an exact
position lookup needs, with one range request per window.
"""

from __future__ import annotations

import bisect
import gzip
import re
import struct
import urllib.request
import zlib
from dataclasses import dataclass
from http.client import IncompleteRead
from pathlib import Path

WINDOW_SHIFT = 14  # tabix leaf bins cover 16 kb
_LEAF_BIN_OFFSET = 4681  # first bin id of the 16 kb level in the UCSC binning scheme
_LEAF_BIN_COUNT = 32768
_MAX_BGZF_BLOCK_SIZE = 65536
_TABIX_MAGIC = b"TBI\x01"
_BGZF_MAGIC = b"\x1f\x8b\x08\x04"


class TabixRangeError(ValueError):
    """The index or a block range could not be read as bgzip+tabix."""


@dataclass(frozen=True)
class ContigWindows:
    """Leaf-window file offsets of one contig: window -> (first, last) virtual offset."""

    leaf_windows: tuple[int, ...]
    leaf_begin: dict[int, int]
    leaf_end: dict[int, int]
    begin: int
    end: int


@dataclass(frozen=True)
class WindowRange:
    """The virtual-offset range holding every record that starts in one window."""

    contig: str
    window: int
    begin: int
    end: int


def window_of(position: int) -> int:
    """The index window of a 1-based position."""

    return (int(position) - 1) >> WINDOW_SHIFT


def parse_tabix_index(payload: bytes) -> dict[str, ContigWindows]:
    """Contig name -> leaf-window offsets from the bytes of a ``.tbi`` file."""

    try:
        raw = gzip.decompress(payload)
    except (OSError, EOFError, zlib.error) as exc:
        raise TabixRangeError(f"tabix index is not gzip data: {exc}") from exc
    if raw[:4] != _TABIX_MAGIC:
        raise TabixRangeError("tabix index does not start with the TBI magic")
    try:
        n_ref, _fmt, _col_seq, _col_beg, _col_end, _meta, _skip, l_nm = struct.unpack_from("<8i", raw, 4)
        offset = 36
        names = [name.decode("utf-8") for name in raw[offset : offset + l_nm].split(b"\x00") if name]
        offset += l_nm
        if l_nm < 0 or offset > len(raw) or len(names) != n_ref or len(set(names)) != n_ref:
            raise TabixRangeError("invalid tabix contig names")
        contigs: dict[str, ContigWindows] = {}
        for ref_index in range(n_ref):
            (n_bin,) = struct.unpack_from("<i", raw, offset)
            if n_bin < 0:
                raise TabixRangeError("invalid tabix bin count")
            offset += 4
            leaf_begin: dict[int, int] = {}
            leaf_end: dict[int, int] = {}
            begin, end = 2**64, 0
            for _ in range(n_bin):
                bin_id, n_chunk = struct.unpack_from("<Ii", raw, offset)
                offset += 8
                if n_chunk < 0 or offset + 16 * n_chunk > len(raw):
                    raise TabixRangeError("invalid tabix chunk count")
                chunks = struct.unpack_from(f"<{2 * n_chunk}Q", raw, offset)
                offset += 16 * n_chunk
                window = int(bin_id) - _LEAF_BIN_OFFSET
                # Parent bins contain real records spanning window boundaries.
                # Pseudo-bins above the leaves contain index statistics.
                if window >= _LEAF_BIN_COUNT or not chunks:
                    continue
                first, last = min(chunks[0::2]), max(chunks[1::2])
                begin, end = min(begin, first), max(end, last)
                if window >= 0:
                    leaf_begin[window] = first
                    leaf_end[window] = last
            (n_intv,) = struct.unpack_from("<i", raw, offset)
            offset += 4 + 8 * n_intv
            if n_intv < 0 or offset > len(raw):
                raise TabixRangeError("truncated tabix linear index")
            contigs[names[ref_index]] = ContigWindows(
                leaf_windows=tuple(sorted(leaf_begin)),
                leaf_begin=leaf_begin,
                leaf_end=leaf_end,
                begin=begin,
                end=end,
            )
    except (struct.error, IndexError, UnicodeError) as exc:
        raise TabixRangeError(f"tabix index is truncated or malformed: {exc}") from exc
    return contigs


def window_range(contig_windows: ContigWindows, contig: str, window: int) -> WindowRange | None:
    """The file range for records starting in ``window``, or None when the index shows none.

    Records are position-sorted, so everything starting in a window lies between
    the last record of the previous indexed window and the first record of the
    next one. That span also holds records the index files under a coarser bin
    because they cross a window boundary.
    """

    windows = contig_windows.leaf_windows
    previous = _nearest_below(windows, window)
    following = _nearest_above(windows, window)
    begin = contig_windows.begin if previous is None else contig_windows.leaf_end[previous]
    end = contig_windows.end if following is None else contig_windows.leaf_begin[following]
    if end <= begin:
        return None
    return WindowRange(contig=contig, window=window, begin=begin, end=end)


def read_bytes(source: str, start: int, end: int, *, user_agent: str, timeout: float = 120.0) -> bytes:
    """Bytes ``[start, end)`` of an HTTP(S) URL or a local file; a short read at end of file is fine."""

    if end <= start:
        return b""
    if source.startswith(("http://", "https://")):
        request = urllib.request.Request(
            source,
            headers={"User-Agent": user_agent, "Range": f"bytes={start}-{end - 1}"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            header = response.headers.get("Content-Range") or ""
            match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+|\*)", header)
            if response.status != 206 or not match or int(match[1]) != start:
                raise TabixRangeError("panel server did not return the requested byte range")
            stop = int(match[2]) + 1
            if stop != end and not (start < stop < end and match[3] == str(stop)):
                raise TabixRangeError("panel server returned an unexpected range end")
            try:
                data = response.read(stop - start + 1)
            except IncompleteRead as exc:
                raise TabixRangeError("incomplete panel response") from exc
            if len(data) != stop - start:
                raise TabixRangeError("incomplete panel response")
            return data
    with Path(source).open("rb") as handle:
        handle.seek(start)
        return handle.read(end - start)


def read_all(source: str, *, user_agent: str, timeout: float = 120.0) -> bytes:
    """The whole of a small file such as a ``.tbi`` index."""

    if source.startswith(("http://", "https://")):
        request = urllib.request.Request(source, headers={"User-Agent": user_agent})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            try:
                return response.read()
            except IncompleteRead as exc:
                raise TabixRangeError("incomplete tabix response") from exc
    return Path(source).read_bytes()


def read_window_lines(source: str, span: WindowRange, *, user_agent: str, timeout: float = 120.0) -> list[bytes]:
    """The complete text lines inside one window's virtual-offset range."""

    data = _read_virtual_range(source, span.begin, span.end, user_agent=user_agent, timeout=timeout)
    return [line.removesuffix(b"\r") for line in data.split(b"\n")]


def read_header_lines(source: str, *, user_agent: str, timeout: float = 120.0) -> list[str]:
    """The ``#`` header lines at the start of a bgzip VCF, read block by block."""

    lines: list[str] = []
    pending = b""
    offset = 0
    while True:
        data = read_bytes(source, offset, offset + 4 * _MAX_BGZF_BLOCK_SIZE, user_agent=user_agent, timeout=timeout)
        if not data:
            return lines
        consumed = 0
        for block, size in _iter_blocks(data):
            consumed += size
            pending += block
            *complete, pending = pending.split(b"\n")
            for line in complete:
                if not line.startswith(b"#"):
                    return lines
                lines.append(line.removesuffix(b"\r").decode("utf-8", errors="replace"))
        if consumed == 0:
            raise TabixRangeError("no complete bgzip block at the start of the file")
        offset += consumed


def _read_virtual_range(source: str, begin: int, end: int, *, user_agent: str, timeout: float) -> bytes:
    begin_block, begin_within = begin >> 16, begin & 0xFFFF
    end_block, end_within = end >> 16, end & 0xFFFF
    data = read_bytes(
        source,
        begin_block,
        end_block + _MAX_BGZF_BLOCK_SIZE,
        user_agent=user_agent,
        timeout=timeout,
    )
    parts: list[bytes] = []
    position = begin_block
    for block, size in _iter_blocks(data):
        if position > end_block or (position == begin_block and begin_within > len(block)):
            raise TabixRangeError("invalid indexed bgzip block boundary")
        if position == end_block:
            if end_within > len(block):
                raise TabixRangeError("indexed end exceeds the decoded block")
            block = block[:end_within]
        if position == begin_block:
            block = block[begin_within:]
        parts.append(block)
        if position >= end_block:
            break
        position += size
    else:
        if position != end_block or end_within:
            raise TabixRangeError("bgzip range ended before the indexed end offset")
    return b"".join(parts)


def _iter_blocks(data: bytes):
    """Yield (decompressed block, compressed size) for each complete bgzip block in ``data``."""

    offset = 0
    total = len(data)
    while offset + 18 <= total:
        if data[offset : offset + 4] != _BGZF_MAGIC:
            raise TabixRangeError("range does not start at a bgzip block boundary")
        (extra_length,) = struct.unpack_from("<H", data, offset + 10)
        if offset + 12 + extra_length > total:
            return
        block_size = _block_size(data, offset + 12, extra_length)
        if block_size < 12 + extra_length + 8:
            raise TabixRangeError("invalid bgzip block size")
        if offset + block_size > total:
            return
        try:
            # Decode the complete gzip member so zlib checks its CRC and size.
            yield zlib.decompress(data[offset : offset + block_size], 31), block_size
        except zlib.error as exc:
            raise TabixRangeError(f"bgzip block failed to decompress: {exc}") from exc
        offset += block_size


def _block_size(data: bytes, extra_start: int, extra_length: int) -> int:
    cursor = extra_start
    extra_end = extra_start + extra_length
    while cursor + 4 <= extra_end:
        subfield_id = data[cursor : cursor + 2]
        (subfield_length,) = struct.unpack_from("<H", data, cursor + 2)
        if cursor + 4 + subfield_length > extra_end or (subfield_id == b"BC" and subfield_length != 2):
            raise TabixRangeError("invalid bgzip extra field")
        if subfield_id == b"BC":
            (size_minus_one,) = struct.unpack_from("<H", data, cursor + 4)
            return size_minus_one + 1
        cursor += 4 + subfield_length
    raise TabixRangeError("bgzip block header has no BC size field")


def _nearest_below(windows: tuple[int, ...], window: int) -> int | None:
    index = bisect.bisect_left(windows, window)
    return windows[index - 1] if index > 0 else None


def _nearest_above(windows: tuple[int, ...], window: int) -> int | None:
    index = bisect.bisect_right(windows, window)
    return windows[index] if index < len(windows) else None
