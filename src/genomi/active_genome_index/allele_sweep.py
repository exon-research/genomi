"""Compare literal ALT observations in coordinate order without an external target list."""

from __future__ import annotations

import heapq
from collections.abc import Iterator
from itertools import combinations
from operator import itemgetter
from typing import Any

from .coordinate_build import require_matching_contig
from .site_join import compatible_references, observed_alleles
from .tabix_calls import TabixCalls

Record = dict[str, Any]
Key = tuple[int, str, str]
Matches = dict[str, list[tuple[int, Record]]]


def _ordered(reader: TabixCalls, name: str, start: int, end: int):
    previous = 0
    for label, row in reader.rows(name, start, end):
        pos = row["pos"]
        if pos < previous:
            raise ValueError(
                "Unsorted VCF records. Sort and reindex before comparing alleles."
            )
        previous = pos
        yield pos, label, row


def _groups(streams, start: int, end: int, trim: bool) -> Iterator[tuple[Key, Matches]]:
    # Minimal trimming can advance an anchor, never move it earlier. Delay only
    # those keys that an unvisited record could still contribute to.
    queue: list[Key] = []
    pending: dict[Key, Matches] = {}
    for pos, label, row in heapq.merge(*streams, key=itemgetter(0)):
        while queue and queue[0][0] < pos:
            key = heapq.heappop(queue)
            yield key, pending.pop(key)
        for ix, _, key in observed_alleles(row, trim=trim):
            if not start <= key[0] <= end:
                continue
            if key not in pending:
                heapq.heappush(queue, key)
                pending[key] = {}
            pending[key].setdefault(label, []).append((ix, row))
    for key in sorted(queue):
        yield key, pending.pop(key)


def _validate_padding(matches: Matches):
    contexts = {
        (row["pos"], row["ref"].upper()) for rows in matches.values() for _, row in rows
    }
    for (left, a), (right, b) in combinations(contexts, 2):
        if not compatible_references(left, a, right, b):
            raise ValueError(
                "Conflicting reference bases in a trimmed group. Compare exact alleles or verify the inputs."
            )


def sweep(
    readers: dict[str, TabixCalls],
    chrom: str,
    start: int,
    end: int,
    trim: bool,
) -> Iterator[Record]:
    aliases = {
        reader: reader.aliases(chrom) for reader in dict.fromkeys(readers.values())
    }
    require_matching_contig(chrom, (reader.bounds for reader in aliases))
    streams = []
    for reader, names in aliases.items():
        reader.check()
        streams.extend(_ordered(reader, contig, start, end) for contig in names)
    for (pos, ref, alt), matches in _groups(streams, start, end, trim):
        if trim:
            _validate_padding(matches)
        result = allele_row(readers, aliases, chrom, (pos, ref, alt), matches)
        # A consumer can stop after any result. Check even a buffered row
        # after resuming, before returning it from a replaced VCF or index.
        for reader in aliases:
            reader.check()
        yield result
    for reader in aliases:
        reader.check()


def allele_row(
    readers: dict[str, TabixCalls], aliases: dict[TabixCalls, list[str]],
    chrom: str, key: Key, matches: Matches,
) -> Record:
    """Assign copies, mask coverage and original fields consistently across allele scans."""
    pos, ref, alt = key
    samples = {}
    stop = pos + len(ref) - 1
    for label, reader in readers.items():
        pairs = matches.get(label, [])
        group = reader.group(
            label, chrom, pos, stop, [row for _, row in pairs], aliases[reader]
        )
        for record, (ix, row) in zip(group["records"], pairs, strict=True):
            # The same source record may appear in more than one ALT group.
            if len(record["alts"]) > 1:
                for name in ("alts", "sample", "format"):
                    record[name] = record[name].copy()
            counts = record["allele_counts"]
            record["alt_index"] = ix
            record["copies"] = counts[ix] if counts is not None else None
            record["basis"] = (
                "exact"
                if row["pos"] == pos and row["ref"].upper() == ref
                else "trimmed"
            )
        samples[label] = group
    return {"chrom": chrom, "pos": pos, "ref": ref, "alt": alt, "samples": samples}
