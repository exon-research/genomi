"""Feed VCF input directly into one AGI writer, including archive members."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any, BinaryIO

from .._agi_schema import _multiprocessing_context, _record_row
from ..vcf import VcfHeader, parse_record_fields, sample_count_from_parts
from .multi_plan import record_role


def _parse(batch, samples):
    rows = []
    for offset, raw in batch:
        parts = raw.decode("utf-8", errors="replace").rstrip("\r\n").split("\t")
        for i in range(sample_count_from_parts(parts, samples)):
            record = parse_record_fields(
                parts, sample_names=samples, sample_index=i, offset=offset, line_length=len(raw),
            )
            rows.append(_record_row(record))
    return rows


@dataclass
class VcfStream:
    file: BinaryIO
    header: VcfHeader
    mixed: bool = False
    bgzf: bool = False

    def workers(self, source: Path, requested: int | None, limit: int | None) -> int:
        if limit is not None:
            return 1
        if requested is not None:
            return max(1, requested)
        size = source.stat().st_size
        if size < 128 * 1024 * 1024:
            return 1
        return max(1, min((os.cpu_count() or 1) - 1, size // (16 * 1024 * 1024)))

    def _batches(self, limit: int | None):
        # Native BGZF has seekable virtual offsets. Archive members and
        # plain streams use uncompressed offsets.
        offset = self.file.tell()
        emitted = 0
        batch = []
        size = 0
        for raw in self.file:
            pos = offset
            offset = self.file.tell() if self.bgzf else offset + len(raw)
            if raw.startswith(b"#") or not raw.strip():
                continue
            if self.mixed and record_role(raw) != "small_calls":
                continue
            batch.append((pos, raw))
            emitted += 1
            size += len(raw)
            if limit is not None and emitted >= limit:
                break
            if size >= 512 * 1024 or len(batch) >= 4096:
                yield batch
                batch = []
                size = 0
        if batch:
            yield batch

    def rows(self, workers: int, limit: int | None) -> Iterator[tuple[Any, ...]]:
        samples = self.header.samples
        if workers == 1:
            for batch in self._batches(limit):
                yield from _parse(batch, samples)
            return
        # Pool.imap can buffer arbitrarily many out-of-order results if SQLite
        # is slower than the workers. Keep at most one wave queued ahead.
        pending = deque()
        with _multiprocessing_context().Pool(workers) as pool:
            for batch in self._batches(limit):
                pending.append(pool.apply_async(_parse, (batch, samples)))
                if len(pending) >= 2 * workers:
                    yield from pending.popleft().get()
            while pending:
                yield from pending.popleft().get()
