"""Reuse local indexed VCF or BCF reads across nearby pysam queries."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Generator, Iterator
from itertools import accumulate, islice
from numbers import Integral
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, Self
from weakref import WeakSet

from .active_genome_index.indexed_vcf import MAX_POS, IndexedPair
from .tables import File

if TYPE_CHECKING:
    from pysam import VariantHeader, VariantRecord

__all__ = ["VariantWindows"]


def _integer(value: int, minimum: int) -> int:
    if (
        not isinstance(value, Integral)
        or isinstance(value, bool)
        or not minimum <= value <= MAX_POS
    ):
        raise ValueError(f"Expected an integer from {minimum} through {MAX_POS}.")
    return int(value)


class _Overflow(NamedTuple):
    """Estimate a local window width from the last full buffer."""

    contig: str
    left: int
    boundary: int
    query: int

    def origin(self, start: int, stop: int) -> int | None:
        width = self.boundary - self.left
        spare = width - (stop - start)
        # Stream wide scans across this dense interval without probing again.
        # A pileup at one position says nothing about its neighbors.
        if spare < 0:
            if start <= self.boundary and self.left < stop:
                return None
            if width == 0:
                # Keep room for reverse reads on either side of a pileup.
                # Before it, reuse the aligned start. After it, skip the pileup.
                return 0 if stop <= self.left else (start + self.boundary + 1) // 2
            return start
        # Center around nearby misses to avoid bouncing between two windows.
        if abs(start - self.query) <= spare:
            return (start + self.query - spare) // 2
        return start - spare // 2


class _Window:
    """Prefix maxima include long deletions that start before shorter calls."""

    def __init__(
        self, contig: str, start: int, stop: int, rows: list[VariantRecord] | None
    ):
        self.contig = contig
        self.start = start
        self.stop = stop
        self.rows = rows
        if rows is not None:
            self.lefts = [r.start for r in rows]
            if any(a > b for a, b in zip(self.lefts, self.lefts[1:])):
                raise ValueError("Expected coordinate-sorted records.")
            self.ends = list(accumulate((r.stop for r in rows), max))

    def covers(self, contig: str, start: int, stop: int) -> bool:
        return self.contig == contig and self.start <= start and stop <= self.stop

    def matching(self, start: int, stop: int) -> Iterator[VariantRecord]:
        assert self.rows is not None
        lo = bisect_right(self.ends, start)
        hi = bisect_left(self.lefts, stop, lo)
        for index in range(lo, hi):
            row = self.rows[index]
            if row.stop > start:
                yield row.copy()


class VariantWindows:
    """Repeated local VCF or BCF queries returning editable pysam VariantRecords.

    with VariantWindows("calls.vcf.gz") as vcf:
        for record in vcf.fetch("chr1", 100, 200):
            print(record.pos, record.alleles)

    Use exact contig names and pysam's zero-based half-open coordinates.
    Each reader retains a single window, shrinking it in dense regions to
    stay within max_records. Oversized requests and VCF windows with spans
    differing from REF length use direct indexed access.
    Use a smaller limit for very wide records. No on-disk cache is created.

    Provide one adjacent .tbi or .csi index. Verify the pair before setting
    allow_older_index=True. The supplied index determines discoverable
    records. The reader does no filtering, liftover or build inference.
    Leave the header unchanged. Close the reader or use a with block.
    """

    def __init__(
        self,
        path: File,
        *,
        window_size: int = 16_384,
        max_records: int = 2_048,
        allow_older_index: bool = False,
    ):
        import pysam

        self._size = _integer(window_size, 1)
        self._limit = _integer(max_records, 1)
        self._files = IndexedPair(Path(path), allow_older_index, kind="BGZF VCF or BCF")
        self._window: _Window | None = None
        self._overflow: _Overflow | None = None
        self._streams: WeakSet[Generator[VariantRecord, None, None]] = WeakSet()
        self._reader = pysam.VariantFile(
            str(self._files.path), index_filename=str(self._files.index)
        )
        try:
            if self._reader.index is None:
                raise ValueError("Unable to open variant index.")
            self._width = len(self._reader.header.samples)
            self._check()
        except BaseException:
            self._reader.close()
            raise

    def __enter__(self) -> Self:
        self._check()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Release cached records, pending iterators and the open file."""
        for stream in list(self._streams):
            stream.close()
        self._window = None
        self._reader.close()

    @property
    def header(self) -> VariantHeader:
        """The pysam header shared by records from this reader."""
        self._check()
        return self._reader.header

    def _check(self) -> None:
        if self._reader.closed:
            raise ValueError("VariantWindows is closed.")
        if len(self._reader.header.samples) != self._width:
            raise ValueError("The pysam sample header changed. Reopen the file.")
        self._files.check()

    def fetch(self, contig: str, start: int, stop: int) -> Iterator[VariantRecord]:
        """Return overlaps with [start, stop) in file order, preserving duplicates.

        start and stop are zero-based, like pysam.VariantFile.fetch. A record
        overlaps when record.start < stop and record.stop > start. Each call
        returns independent records. Consume iterators before closing the file.
        """
        if not isinstance(contig, str) or not contig or "\x00" in contig:
            raise ValueError("Supply an exact contig name.")
        start, stop = _integer(start, 0), _integer(stop, 0)
        if stop < start:
            raise ValueError("stop precedes start.")
        self._check()
        if contig not in self._reader.header.contigs:
            raise ValueError("Unknown contig.")
        stream = self._fetch(contig, start, stop)
        self._streams.add(stream)
        return stream

    def _load(self, contig: str, start: int, stop: int) -> _Window | None:
        left = start // self._size * self._size
        right = min(MAX_POS, ((stop - 1) // self._size + 1) * self._size)
        hint = self._overflow
        if hint and hint.contig == contig and left <= hint.left < right:
            origin = hint.origin(start, stop)
            if origin is None:
                return None
            left = max(left, origin)

        self._window = None
        source = self._reader.fetch(contig, left, right)
        try:
            rows = list(islice(source, self._limit + 1))
        except ValueError:
            if not self._reader.is_vcf or (left, right) == (start, stop):
                raise
            # A malformed VCF row may be outside the requested interval.
            self._check()
            self._window = _Window(contig, left, right, None)
            return self._window
        self._check()
        if len(rows) > self._limit:
            # Only the interval before the first omitted start is complete.
            # Never split a group of records that share that coordinate.
            right = max(left, rows.pop().start)
            # A leading gap says nothing about the density of the records.
            first = max(left, rows[0].start)
            self._overflow = _Overflow(contig, first, right, start)
            if stop > right:
                # The next nearby read can use the density estimate. Avoid
                # retrying this miss, which might itself exceed the limit.
                return None
            while rows and rows[-1].start == right:
                rows.pop()

        # Tabix can index a narrower span than pysam derives from a VCF
        # record (for example SVLEN without END). A broader prefetch must
        # never add a call that a direct fetch for this interval would miss.
        direct = self._reader.is_vcf and any(r.rlen != len(r.ref) for r in rows)
        window = _Window(contig, left, right, None if direct else rows)
        self._window = window
        return window

    def _fetch(
        self, contig: str, start: int, stop: int
    ) -> Generator[VariantRecord, None, None]:
        if start == stop:
            return
        self._check()
        if self._window is not None and self._window.covers(contig, start, stop):
            window = self._window
        else:
            window = self._load(contig, start, stop)
        if window is not None and window.rows is not None:
            rows = window.matching(start, stop)
        else:
            # A direct query may stay open while another iterator advances.
            source = self._reader.fetch(contig, start, stop, reopen=True)
            rows = (r for r in source if r.start < stop and r.stop > start)
        for row in rows:
            if len(row.header.samples) != self._width:
                raise ValueError("The pysam sample header changed. Reopen the file.")
            yield row
        self._check()
