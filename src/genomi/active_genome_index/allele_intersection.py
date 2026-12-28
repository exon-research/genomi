"""Intersect local sites-only VCFs and sample ALT lists before decoding genotypes."""

from __future__ import annotations

import heapq
from collections import defaultdict
from collections.abc import Iterator
from contextlib import ExitStack, closing
from itertools import groupby
from operator import itemgetter

from .allele_sweep import Key, Matches, Record, allele_row
from .coordinate_build import require_matching_contig
from .indexed_vcf import IndexedVCF
from .site_join import literal_alleles, observed_alleles
from .tabix_calls import TabixCalls, observation
from .vcf_alleles import validate_alleles


def _ordered(reader: IndexedVCF, name: str, rows, start: int, end: int):
    previous = 0
    for raw in rows:
        # Keep wide FORMAT columns and INFO annotations intact until a position agrees.
        contig, field, *_ = raw.split("\t", 2)
        if contig != name or raw.count("\t") + 1 != reader.width:
            raise ValueError(
                "Indexed VCF record disagrees with the selected contig or header."
            )
        pos = reader.position(contig, field)
        if pos is None:
            continue
        if pos < previous:
            raise ValueError("Sort and reindex the VCF before matching alleles.")
        previous = pos
        if start <= pos <= end:
            yield pos, reader, raw


def _anchored(stack, sources, start, end):
    streams = []
    for reader, names in sources.items():
        reader.check()
        for name in names:
            rows = stack.enter_context(closing(reader.lines(name, start, end)))
            streams.append(_ordered(reader, name, rows, start, end))
    return groupby(heapq.merge(*streams, key=itemgetter(0)), key=itemgetter(0))


def _annotations(rows) -> dict[Key, list[Record]]:
    result = defaultdict(list)
    for pos, reader, raw in rows:
        chrom, _, identifier, ref, alt, qual, flt, info = raw.split("\t")
        validate_alleles(ref, alt)
        if reader.bounds.span_exclusion(chrom, pos, pos, ref):
            raise ValueError("Sites VCF reference span exceeds the contig.")
        for index, key, _ in literal_alleles(
            pos, ref.upper(), alt.split(","), trim=False
        ):
            result[key].append(
                {
                    "chrom": chrom,
                    "pos": pos,
                    "id": identifier,
                    "ref": ref,
                    "alt": alt,
                    "alt_index": index,
                    "qual": qual,
                    "filter": flt,
                    "info_raw": info,
                }
            )
    return result


def _observations(
    rows, wanted: dict[Key, list[Record]], start, end
) -> dict[Key, Matches]:
    result: dict[Key, Matches] = {}
    for pos, reader, raw in rows:
        fields = raw.split("\t")
        ref = fields[3].upper()
        if not any((pos, ref, a.upper()) in wanted for a in fields[4].split(",")):
            continue
        validate_alleles(fields[3], fields[4])
        for label, selection in reader.columns.items():
            row = observation(fields, selection, start, end)
            if row is None:
                continue
            for i, key, _ in observed_alleles(row, trim=False):
                if key in wanted:
                    result.setdefault(key, {}).setdefault(label, []).append((i, row))
    return result


def intersect(
    readers: dict[str, TabixCalls], sites: IndexedVCF, chrom: str, start: int, end: int
) -> Iterator[Record]:
    """Use sorted cursors on each side. Ties are bounded by one POS per source."""
    aliases = {r: r.aliases(chrom) for r in dict.fromkeys(readers.values())}
    require_matching_contig(chrom, (reader.bounds for reader in (sites, *aliases)))
    with ExitStack() as stack:
        observed = _anchored(stack, aliases, start, end)
        annotated = _anchored(stack, {sites: sites.aliases(chrom)}, start, end)
        left, right = next(observed, None), next(annotated, None)
        while left and right:
            if left[0] < right[0]:
                left = next(observed, None)
            elif left[0] > right[0]:
                right = next(annotated, None)
            else:
                wanted = _annotations(right[1])
                matches = _observations(left[1], wanted, start, end)
                for key in sorted(matches):
                    for reader in aliases:
                        reader.check()
                    sites.check()
                    result = allele_row(readers, aliases, chrom, key, matches[key])
                    result["sites"] = wanted[key]
                    yield result
                left, right = next(observed, None), next(annotated, None)
    sites.check()
    for reader in aliases:
        reader.check()
