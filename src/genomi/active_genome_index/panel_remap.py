"""Join same-chromosome SNVs after a reciprocal local assembly conversion."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import closing
from itertools import groupby, islice
from operator import itemgetter

from ..coordinates import chromosome_key
from ..runtime.liftover import LocalChainPair
from .coordinate_build import require_matching_contig
from .panel_alignment import Source, _Locus, _Site, _records
from .panel_positions import windows


def _positions(source, label, chrom, regions, sites):
    """Reduce each anchor position as it arrives, including duplicate rows."""
    with closing(_records(label, source, chrom, regions, sites)) as stream:
        for pos, group in groupby(stream, itemgetter(0)):
            locus = _Locus(pos)
            for item in group:
                locus.add(item, snvs=True)
            if locus.matches:
                yield locus


def _lookup(loci, chain, chrom, targets):
    # The reverse map is single valued, so two accepted positions cannot
    # select the same target. Keep rejected loci for a left join.
    index = {}
    for locus in loci:
        hit = chain.map_position(chrom, locus.pos)
        if hit is None:
            continue
        name, pos, strand = hit
        if chromosome_key(name) != chromosome_key(chrom):
            continue
        if any(src.reader.bounds.exclusion(chrom, pos) for src in targets):
            raise ValueError("Lifted position exceeds target contig bounds.")
        if pos in index:
            raise ValueError("Conflicting reciprocal positions.")
        locus.mapped = (pos, strand)
        index[pos] = locus
    return index


def _join(label, source, chrom, index, converted):
    if not index:
        return
    sites = frozenset(index)
    regions = tuple(windows(sites))
    with closing(_records(label, source, chrom, regions, sites)) as stream:
        for item in stream:
            locus = index[item[0]]
            reverse = converted and locus.mapped[1] == "-"
            locus.add(item, snvs=True, reverse=reverse, existing_only=True)


def lifted_sites(
    sources: Mapping[str, Source],
    chrom: str,
    regions: tuple[tuple[int, int], ...],
    sites: frozenset[int] | None,
    chain: LocalChainPair,
    left: bool,
    size: int,
) -> Iterator[_Site]:
    """Read one bounded group of distinct anchor positions, then fetch the rest."""
    anchor = next(iter(sources))
    targets = {
        key: src
        for key, src in sources.items()
        if src.reader.bounds.genome_build == chain.target_build
    }
    for build in (chain.source_build, chain.target_build):
        headers = (
            s.reader.bounds
            for s in sources.values()
            if s.reader.bounds.genome_build == build
        )
        require_matching_contig(
            chrom, headers, chain_length=chain.contig_length(build, chrom)
        )
    for label, source in sources.items():
        if len(source.reader.aliases(chrom)) > 1:
            raise ValueError(f"Multiple contig aliases in panel {label}.")
    with closing(_positions(sources[anchor], anchor, chrom, regions, sites)) as stream:
        while loci := list(islice(stream, size)):
            remote = _lookup(loci, chain, chrom, targets.values())
            local = {v.pos: v for v in loci}
            for key, source in sources.items():
                if key != anchor:
                    converted = key in targets
                    _join(key, source, chrom, remote if converted else local, converted)
            for locus in loci:
                yield from locus.alleles(len(sources), left)
