"""Merge one chromosome of indexed panels by exact sequence allele before decoding GT."""

from __future__ import annotations

import heapq
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from typing import TYPE_CHECKING

import numpy as np

from .aligned_calls import AlignedCalls
from .coordinate_build import require_matching_contig
from .genotype_matrix import genotype_batch
from .indexed_vcf import IndexedVCF
from .panel_records import projected_row, region_lines, scan_regions

if TYPE_CHECKING:
    from ..runtime.liftover import LocalChainPair

_BASES = frozenset("ACGT")
_COMPLEMENT = dict(zip("ACGT", "TGCA", strict=True))


@dataclass(frozen=True, eq=False)
class LiftedPositions:
    """Coordinates in the other assembly. Position zero and empty strand mean no accepted mapping."""

    source_build: str
    target_build: str
    chain_sha256: tuple[str, str]
    pos: np.ndarray
    strand: np.ndarray


@dataclass(frozen=True, eq=False)
class PanelAlignment:
    """Literal allele rows in ascending POS, REF, ALT order, with one view per panel."""

    chrom: str
    pos: np.ndarray
    ref: np.ndarray
    alt: np.ndarray
    shared_samples: tuple[str, ...]
    sources: dict[str, AlignedCalls]
    liftover: LiftedPositions | None = None

    def __getitem__(self, label: str) -> AlignedCalls:
        return self.sources[label]


@dataclass(frozen=True)
class Source:
    reader: IndexedVCF
    samples: tuple[str, ...]
    columns: tuple[int, ...] | None


@dataclass
class _Match:
    row: list[str]
    allele: int
    count: int = 1


@dataclass(frozen=True)
class _Site:
    pos: int
    ref: str
    alt: str
    records: dict[str, int]
    matches: dict[str, _Match]
    mapped: tuple[int, str] | None = None


class _Locus:
    """Count one position before deciding which literal alleles to decode."""

    def __init__(self, pos: int):
        self.pos = pos
        self.records: dict[str, int] = {}
        self.matches: dict[tuple[str, str], dict[str, _Match]] = {}
        self.mapped: tuple[int, str] | None = None

    def add(self, item, *, snvs=False, reverse=False, existing_only=False):
        pos, label, raw, width, take, bounds = item
        row = projected_row(raw, width, take, bounds, pos)
        self.records[label] = self.records.get(label, 0) + 1
        ref = row[3].upper()
        if not _BASES.issuperset(ref) or (snvs and len(ref) != 1):
            return
        seen = set()
        for i, alt in enumerate(row[4].upper().split(","), 1):
            if not _BASES.issuperset(alt):
                continue
            if alt == ref or alt in seen:
                raise ValueError(
                    "Expected distinct literal alleles within a VCF record."
                )
            seen.add(alt)
            if snvs and len(alt) != 1:
                continue
            # Compare oriented keys only. Never rewrite native REF/ALT or GT.
            key = (_COMPLEMENT[ref], _COMPLEMENT[alt]) if reverse else (ref, alt)
            if existing_only and key not in self.matches:
                continue
            hit = self.matches.setdefault(key, {})
            if label in hit:
                hit[label].count += 1
            else:
                hit[label] = _Match(row, i)

    def alleles(self, width, include_partial):
        for (ref, alt), hits in sorted(self.matches.items()):
            if include_partial or len(hits) == width:
                yield _Site(self.pos, ref, alt, self.records, hits, self.mapped)


def _records(label, source, chrom, regions, sites):
    reader = source.reader
    names = reader.aliases(chrom)
    if len(names) > 1:
        raise ValueError(
            f"Multiple contig aliases in panel {label}. Resolve the contig before alignment."
        )
    if not names:
        return
    previous = 0
    take = (
        np.asarray(source.columns, dtype=np.intp)
        if source.columns is not None
        else None
    )
    width = len(reader.samples)
    with closing(region_lines(reader, names[0], regions, sites)) as stream:
        for pos, raw in stream:
            if pos < previous:
                raise ValueError("Indexed panel records must be sorted by position.")
            previous = pos
            yield pos, label, raw, width, take, reader.bounds


def _shared_positions(streams):
    """Advance lagging cursors to the leading POS, retaining all rows at ties.

    This needs only one undecoded line per input. Stop at the first exhausted
    stream rather than scanning unrelated suffixes of the other panels.
    """
    pending = [next(stream, None) for stream in streams]
    while all(pending):
        target = max(item[0] for item in pending)
        for i, stream in enumerate(streams):
            while pending[i][0] < target:
                pending[i] = next(stream, None)
                if pending[i] is None:
                    return
            if pending[i][0] > target:
                break
        else:
            for i, stream in enumerate(streams):
                while pending[i] is not None and pending[i][0] == target:
                    yield pending[i]
                    pending[i] = next(stream, None)


def _alleles(streams, width, outer):
    # Keep only one example of each repeated match, so repeated records
    # affect ambiguity without producing a Cartesian product.
    by_pos = itemgetter(0)
    merged = heapq.merge(*streams, key=by_pos) if outer else _shared_positions(streams)
    for pos, group in groupby(merged, by_pos):
        locus = _Locus(pos)
        for item in group:
            locus.add(item)
        yield from locus.alleles(width, outer)


def _calls(
    sites: list[_Site], label: str, source: Source, columns: np.ndarray
) -> AlignedCalls:
    positions = np.empty(len(sites), dtype=np.intp)
    matches = np.zeros(len(sites), dtype=np.intp)
    rows = []
    indices = []
    alts = []
    for i, site in enumerate(sites):
        positions[i] = site.records.get(label, 0)
        match = site.matches.get(label)
        if match is None:
            continue
        matches[i] = match.count
        if match.count == 1:
            indices.append(i)
            alts.append(match.allele)
            rows.append(match.row)
    return AlignedCalls(
        source.samples,
        columns.copy(),
        positions,
        matches,
        np.asarray(indices, dtype=np.intp),
        np.asarray(alts, dtype=np.intp),
        genotype_batch(rows, source.samples) if rows else None,
        source.reader.format_declarations,
    )


def _shared(sources):
    indexes = {
        k: {sample: i for i, sample in enumerate(s.samples)} for k, s in sources.items()
    }
    first = next(iter(indexes.values()))
    names = tuple(n for n in first if all(n in col for col in indexes.values()))
    return names, {
        k: np.asarray([idx[n] for n in names], dtype=np.intp)
        for k, idx in indexes.items()
    }


def _project(source: Source, names: tuple[str, ...], columns: np.ndarray) -> Source:
    """Compose the panel's selection with the common order before decoding."""
    if source.samples == names:
        return source
    if source.reader.samples == names:
        return Source(source.reader, names, None)
    if source.columns is None:
        take = tuple(map(int, columns))
    else:
        take = tuple(source.columns[i] for i in columns)
    return Source(source.reader, names, take)


def aligned_batches(
    sources: Mapping[str, Source],
    chrom: str,
    start: int,
    stop: int,
    sites: frozenset[int] | None,
    outer: bool,
    size: int,
    *,
    shared_only: bool,
    chain: LocalChainPair | None = None,
    left: bool = False,
) -> Iterator[PanelAlignment]:
    if not isinstance(shared_only, bool):
        raise ValueError("shared must be boolean.")
    shared, columns = _shared(sources)
    if shared_only:
        if not shared:
            raise ValueError("No common sample names across selected panels.")
        sources = {
            key: _project(src, shared, columns[key]) for key, src in sources.items()
        }
        common = np.arange(len(shared), dtype=np.intp)
        columns = dict.fromkeys(sources, common)

    def check():
        for source in sources.values():
            source.reader.check()

    def batch(rows):
        lifted = None
        if chain is not None:
            mapped = [r.mapped or (0, "") for r in rows]
            lifted = LiftedPositions(
                chain.source_build,
                chain.target_build,
                chain.chain_sha256,
                np.asarray([p for p, _ in mapped], dtype=np.int64),
                np.asarray([s for _, s in mapped], dtype="U1"),
            )
        group = PanelAlignment(
            chrom,
            np.asarray([r.pos for r in rows], dtype=np.int64),
            np.asarray([r.ref for r in rows], dtype=object),
            np.asarray([r.alt for r in rows], dtype=object),
            shared,
            {
                name: _calls(rows, name, src, columns[name])
                for name, src in sources.items()
            },
            lifted,
        )
        check()
        return group

    check()
    regions = scan_regions(start, stop, sites)
    with ExitStack() as stack:
        if chain is None:
            require_matching_contig(chrom, (s.reader.bounds for s in sources.values()))
            streams = [
                stack.enter_context(closing(_records(name, src, chrom, regions, sites)))
                for name, src in sources.items()
            ]
            selected = _alleles(streams, len(sources), outer)
        else:
            from .panel_remap import lifted_sites

            selected = lifted_sites(sources, chrom, regions, sites, chain, left, size)
        rows = []
        for site in stack.enter_context(closing(selected)):
            rows.append(site)
            if len(rows) == size:
                yield batch(rows)
                rows.clear()
        if rows:
            yield batch(rows)
    check()
