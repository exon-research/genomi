"""Exact union coverage of closed intervals by a supplied same-build BED track."""

from __future__ import annotations

import gzip
import hashlib
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path

from ..coordinates import chromosome_aliases
from .coordinate_build import check_table_build


@dataclass(frozen=True)
class _Union:
    starts: list[int]
    ends: list[int]
    bases: list[int]

    @classmethod
    def merge(cls, spans: list[tuple[int, int]]) -> _Union:
        starts, ends = [], []
        for left, right in sorted(spans):
            if ends and left <= ends[-1] + 1:
                ends[-1] = max(ends[-1], right)
            else:
                starts.append(left)
                ends.append(right)
        lengths = (right - left + 1 for left, right in zip(starts, ends, strict=True))
        return cls(starts, ends, list(accumulate(lengths, initial=0)))

    def covered(self, left: int, right: int) -> int:
        first = bisect_left(self.ends, left)
        stop = bisect_right(self.starts, right)
        if first == stop:
            return 0
        before = max(0, left - self.starts[first])
        after = max(0, self.ends[stop - 1] - right)
        return self.bases[stop] - self.bases[first] - before - after


def _contig(chrom: str) -> str:
    return min(chromosome_aliases(chrom))


@dataclass(frozen=True)
class IntervalMask:
    digest: str
    tracks: dict[str, _Union]

    def coverage(self, chrom: str, start: int, end: int) -> dict:
        track = self.tracks.get(_contig(chrom))
        count = track.covered(start, end) if track else 0
        return {
            "mask_covered_bases": count,
            "mask_overlap": "full" if count == end - start + 1 else "partial" if count else "none",
        }


def read_mask(
    path: Path, targets: Iterable[tuple[str, int, int]] | None, *, genome_build: str | None = None,
) -> IntervalMask:
    """Read all BED3 coordinates or retain only those touching a known set of spans."""
    if not path.is_file() or not path.name.lower().endswith((".bed", ".bed.gz", ".bed.bgz")):
        raise ValueError("Supply a local .bed, .bed.gz or .bed.bgz file.")
    regions = defaultdict(list)
    if targets is not None:
        for chrom, start, end in targets:
            regions[_contig(chrom)].append((start, end))
    wanted = {key: _Union.merge(spans) for key, spans in regions.items()}
    matching = defaultdict(list)
    digest = hashlib.sha256()
    with (path.open("rb") if path.suffix.lower() == ".bed" else gzip.open(path, "rb")) as stream:
        for number, line in enumerate(stream, 1):
            digest.update(line)
            if not line.strip() or line.lstrip().startswith((b"#", b"track ", b"browser ")):
                if genome_build:
                    check_table_build([line.decode("utf-8").strip()], genome_build)
                continue
            # Preserve empty BED fields. A numeric name cannot replace a missing coordinate.
            fields = line.rstrip(b"\r\n").split(b"\t", 3) if b"\t" in line else line.split(None, 3)
            if (len(fields) < 3 or not fields[0] or not fields[1].isdigit() or not fields[2].isdigit()
                    or max(len(fields[1]), len(fields[2])) > 19 or int(fields[1]) >= int(fields[2])):
                raise ValueError(f"Invalid BED interval on line {number}. Use nonempty zero-based half-open spans.")
            key = _contig(fields[0].decode("utf-8"))
            start, end = int(fields[1]) + 1, int(fields[2])
            if targets is None or (key in wanted and wanted[key].covered(start, end)):
                matching[key].append((start, end))
    return IntervalMask(digest.hexdigest(), {k: _Union.merge(v) for k, v in matching.items()})
