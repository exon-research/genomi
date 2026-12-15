"""Stream fragment depth as runs, with memory proportional to active alignments."""

from __future__ import annotations

import heapq
import re
from collections.abc import Iterator
from itertools import groupby
from pathlib import Path

import pysam

from .alignment_reference import local_file

_PASSING_BASES = re.compile(r"[5-~]+")  # Phred + 33, at least Q20
_UNCALLED_BASES = re.compile("[^ACGT]")
_SKIP_FLAGS = 0x4 | 0x100 | 0x200 | 0x400 | 0x800  # unmapped, secondary, QC failed, duplicate, supplementary


def _segments(read: pysam.AlignedSegment) -> Iterator[tuple[int, int]]:
    """Project contiguous high-quality read intervals onto 0-based reference coordinates."""
    quality = read.qual
    sequence = read.query_sequence
    if not quality or not sequence:
        return
    if _UNCALLED_BASES.search(sequence):
        quality = "".join(q if b in "ACGT" else "!" for b, q in zip(sequence, quality, strict=True))
    start, query = read.reference_start, 0
    for op, size in read.cigartuples or ():
        if op in (0, 7, 8):  # M, =, X
            for match in _PASSING_BASES.finditer(quality, query, query + size):
                yield start + match.start() - query, start + match.end() - query
            query += size
            start += size
        elif op in (1, 4):  # insertion, soft clip
            query += size
        elif op in (2, 3):  # deletion, reference skip
            start += size
        elif op not in (5, 6):
            raise ValueError("Unsupported alignment CIGAR operation.")


def _changes_with_watermark(reads: Iterator[pysam.AlignedSegment]) -> Iterator[tuple[int, int, int]]:
    """Emit per-read interval deltas, cancelling each overlapping mate interval once."""
    mates: dict[tuple[str, str], tuple[int, list[tuple[int, int]]]] = {}
    expiry: list[tuple[int, tuple[str, str]]] = []
    last = -1
    for read in reads:
        start = read.reference_start
        if start < last:
            raise ValueError("Alignment depth requires coordinate-sorted reads.")
        last = start
        while expiry and expiry[0][0] <= start:
            end, key = heapq.heappop(expiry)
            if key in mates and mates[key][0] == end:
                del mates[key]
        runs = list(_segments(read))
        if not runs:
            continue
        other = None
        if read.is_paired and read.query_name:
            key = (read.get_tag("RG") if read.has_tag("RG") else "", read.query_name)
            other = mates.pop(key, None)
            if other is None:
                end = runs[-1][1]
                mates[key] = (end, runs)
                heapq.heappush(expiry, (end, key))
        j = 0
        for left, right in runs:
            if other:
                earlier = other[1]
                while j < len(earlier) and earlier[j][1] <= left:
                    j += 1
                while j < len(earlier) and earlier[j][0] < right:
                    if earlier[j][0] > left:
                        yield left, earlier[j][0], start
                    left = max(left, earlier[j][1])
                    if left >= right:
                        break
                    j += 1
            if left < right:
                yield left, right, start
    yield 0, 0, 1 << 63  # Flush all remaining boundaries at contig end.


def iter_depth_tiles(bam: Path) -> Iterator[tuple[str, int, int, int]]:
    """Yield 1-based closed runs of positive depth. No allele or genotype is inferred."""
    with pysam.AlignmentFile(str(local_file(bam)), "rb") as stream:
        if not stream.is_bam:
            raise ValueError("Depth requires a verified local BAM.")
        reads = (r for r in stream if not r.flag & _SKIP_FLAGS and 20 <= r.mapping_quality < 255)
        last_id = -1
        for ref_id, group in groupby(reads, key=lambda r: r.reference_id):
            if ref_id <= last_id:
                raise ValueError("Alignment depth requires coordinate-sorted reads.")
            last_id = ref_id
            chrom = stream.get_reference_name(ref_id)
            changes: dict[int, int] = {}
            pending: list[int] = []
            depth = left = 0
            for start, end, floor in _changes_with_watermark(group):
                while pending and pending[0] < floor:
                    pos = heapq.heappop(pending)
                    delta = changes.pop(pos)
                    if delta:
                        if depth:
                            yield chrom, left + 1, pos, depth
                        depth += delta
                        left = pos
                if start != end:
                    for pos, delta in ((start, 1), (end, -1)):
                        if pos not in changes:
                            heapq.heappush(pending, pos)
                            changes[pos] = 0
                        changes[pos] += delta
