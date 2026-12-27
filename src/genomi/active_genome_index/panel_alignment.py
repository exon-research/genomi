"""Merge one chromosome of indexed panels by exact sequence allele before decoding GT."""

from __future__ import annotations

import heapq
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter

import numpy as np

from .genotype_matrix import GenotypeBatch, genotype_batch
from .indexed_vcf import IndexedVCF
from .panel_records import projected_row, region_lines, scan_regions

_BASES = frozenset("ACGT")


@dataclass(frozen=True, eq=False)
class AlignedCalls:
    """One source on a common allele axis. Count records before using their calls.

    position_count includes every record starting at POS. match_count counts
    exact REF/ALT matches. Only unique matches have rows in batch, which is
    None if there are none. indices maps its rows back into the alignment.
    alt_index gives the 1-based ALT index in each original record, including
    when a multiallelic record contributes to several rows. shared_columns
    indexes this source's samples in the alignment's shared sample order.
    """

    samples: tuple[str, ...]
    shared_columns: np.ndarray
    position_count: np.ndarray
    match_count: np.ndarray
    indices: np.ndarray
    alt_index: np.ndarray
    batch: GenotypeBatch | None

    def _counts(self, ploidy: bool, shared: bool) -> np.ndarray:
        if not isinstance(shared, bool):
            raise ValueError("shared must be boolean.")
        width = len(self.shared_columns) if shared else len(self.samples)
        out = np.full((len(self.match_count), width), np.nan)
        if self.batch is not None:
            batch = self.batch
            values = (
                batch.ploidy
                if ploidy
                else (batch.gt == self.alt_index[:, None, None]).sum(axis=2)
            )
            resolved = np.where(batch.called, values, np.nan)
            out[self.indices] = resolved[:, self.shared_columns] if shared else resolved
        return out

    def dosage(self, *, shared: bool = False) -> np.ndarray:
        """Target ALT copies per allele and sample, NaN for ambiguous, absent or incomplete calls."""
        return self._counts(False, shared)

    def called_ploidy(self, *, shared: bool = False) -> np.ndarray:
        """Copy denominators with the same missingness and sample order as dosage()."""
        return self._counts(True, shared)


@dataclass(frozen=True, eq=False)
class PanelAlignment:
    """Literal allele rows in ascending POS, REF, ALT order, with one view per panel."""

    chrom: str
    pos: np.ndarray
    ref: np.ndarray
    alt: np.ndarray
    shared_samples: tuple[str, ...]
    sources: dict[str, AlignedCalls]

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


@dataclass
class _Site:
    pos: int
    ref: str
    alt: str
    records: dict[str, int]
    matches: dict[str, _Match]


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
            yield pos, label, raw, width, take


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
        counts: dict[str, int] = {}
        matches: dict[tuple[str, str], dict[str, _Match]] = {}
        for _, label, raw, sample_count, take in group:
            row = projected_row(raw, sample_count, take)
            counts[label] = counts.get(label, 0) + 1
            ref = row[3].upper()
            if not _BASES.issuperset(ref):
                continue
            seen = set()
            for i, alt in enumerate(row[4].upper().split(","), 1):
                if not _BASES.issuperset(alt):
                    continue
                if alt == ref or alt in seen:
                    raise ValueError(
                        "Expected distinct literal alleles within a VCF record."
                    )
                seen.add(alt)
                hit = matches.setdefault((ref, alt), {})
                if label in hit:
                    hit[label].count += 1
                else:
                    hit[label] = _Match(row, i)
        for (ref, alt), hit in sorted(matches.items()):
            if outer or len(hit) == width:
                yield _Site(pos, ref, alt, counts, hit)


def _calls(
    sites: list[_Site], label: str, samples: tuple[str, ...], columns: np.ndarray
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
        samples,
        columns.copy(),
        positions,
        matches,
        np.asarray(indices, dtype=np.intp),
        np.asarray(alts, dtype=np.intp),
        genotype_batch(rows, samples) if rows else None,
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


def aligned_batches(
    sources: Mapping[str, Source],
    chrom: str,
    start: int,
    stop: int,
    sites: frozenset[int] | None,
    outer: bool,
    size: int,
) -> Iterator[PanelAlignment]:
    shared, columns = _shared(sources)

    def check():
        for source in sources.values():
            source.reader.check()

    def batch(rows):
        group = PanelAlignment(
            chrom,
            np.asarray([r.pos for r in rows], dtype=np.int64),
            np.asarray([r.ref for r in rows], dtype=object),
            np.asarray([r.alt for r in rows], dtype=object),
            shared,
            {
                name: _calls(rows, name, src.samples, columns[name])
                for name, src in sources.items()
            },
        )
        check()
        return group

    check()
    regions = scan_regions(start, stop, sites)
    with ExitStack() as stack:
        streams = [
            stack.enter_context(closing(_records(name, src, chrom, regions, sites)))
            for name, src in sources.items()
        ]
        rows = []
        for site in _alleles(streams, len(sources), outer):
            rows.append(site)
            if len(rows) == size:
                yield batch(rows)
                rows.clear()
        if rows:
            yield batch(rows)
    check()
