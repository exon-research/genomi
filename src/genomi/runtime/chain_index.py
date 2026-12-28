"""Index UCSC chain blocks for unique point lookups, independent of score."""

from __future__ import annotations

from bisect import bisect_right
from typing import BinaryIO, NamedTuple

from ..coordinates import chromosome_key


class _Block(NamedTuple):
    start: int
    end: int
    target: str
    strand: str
    intercept: int


class _Contig:
    """Keep the two furthest exclusive ends of every start-sorted prefix.

    At a query point, only blocks starting at or before the point can match.
    Exactly one matches when the greatest end extends past the point and
    the second-greatest does not. Equal ends count twice, even for blocks
    with identical targets or different scores.
    """

    def __init__(self, blocks: list[_Block]) -> None:
        blocks.sort(key=lambda block: block.start)
        self.starts: list[int] = []
        self.prefixes: list[tuple[int, _Block]] = []
        best = blocks[0]
        second = 0
        for i, block in enumerate(blocks):
            if i and block.end >= best.end:
                second, best = best.end, block
            elif i and block.end > second:
                second = block.end
            self.starts.append(block.start)
            self.prefixes.append((second, best))

    def unique(self, pos: int) -> tuple[str, int, str] | None:
        i = bisect_right(self.starts, pos) - 1
        if i < 0:
            return None
        second, block = self.prefixes[i]
        if not second <= pos < block.end:
            return None
        offset = pos if block.strand == "+" else -pos
        return block.target, block.intercept + offset, block.strand


def _declare(
    lengths: dict[str, int], name: str, size: int, start: int, end: int
) -> None:
    if not 0 <= start < end <= size:
        raise ValueError(f"Invalid chain interval on {name}.")
    if lengths.setdefault(name, size) != size:
        raise ValueError(f"Conflicting chain lengths for {name}.")


def _spellings(declarations: dict[str, int]) -> dict[str, str]:
    names: dict[str, str] = {}
    for name in declarations:
        key = chromosome_key(name)
        if names.setdefault(key, name) != name:
            raise ValueError(f"Multiple chain contig aliases for {name}.")
    return names


class ChainIndex:
    """Retain contig declarations and ungapped mappings from pyliftover."""

    def __init__(self, stream: BinaryIO):
        from pyliftover.chainfile import LiftOverChain

        sources: dict[str, int] = {}
        targets: dict[str, int] = {}
        grouped: dict[str, list[_Block]] = {}
        for header in stream:
            if header.startswith(b"#") or not header.strip():
                continue
            tokens = header.split()
            if tokens[0] != b"chain" or len(tokens) not in (12, 13):
                raise ValueError("Invalid UCSC chain header.")
            # The upstream parser raises plain Exception on inconsistent
            # block totals. Never skip a chain that might disqualify a hit.
            try:
                chain = LiftOverChain(header, stream)
            except Exception as exc:
                raise ValueError("Invalid UCSC chain record.") from exc
            _declare(
                sources,
                chain.source_name,
                chain.source_size,
                chain.source_start,
                chain.source_end,
            )
            _declare(
                targets,
                chain.target_name,
                chain.target_size,
                chain.target_start,
                chain.target_end,
            )
            records = grouped.setdefault(chain.source_name, [])
            prev_end, prev_target = chain.source_start, chain.target_start
            strand = chain.target_strand
            for start, end, target in chain.blocks:
                if start < prev_end or end <= start or target < prev_target:
                    raise ValueError("Invalid chain block length or gap.")
                prev_end, prev_target = end, target + (end - start)
                # Target coordinates in minus-strand blocks are offsets
                # along the reverse complement. Convert to the forward axis.
                intercept = target - start
                if strand == "-":
                    intercept = chain.target_size - 1 - intercept
                records.append(_Block(start, end, chain.target_name, strand, intercept))
        self.sources, self.targets = sources, targets
        self._names = _spellings(sources)
        _spellings(targets)
        self._contigs = {name: _Contig(blocks) for name, blocks in grouped.items()}

    def source_name(self, chrom: str) -> str | None:
        """Resolve aliases to the original source spelling of one declared contig."""
        return self._names.get(chromosome_key(chrom))

    def unique(self, contig: str, pos: int) -> tuple[str, int, str] | None:
        """Return (contig, position, strand) in zero-based coordinates."""
        index = self._contigs.get(contig)
        return None if index is None else index.unique(pos)
