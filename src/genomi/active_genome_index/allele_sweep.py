"""Compare literal ALT observations in coordinate order without an external target list."""

from __future__ import annotations

import heapq
from collections.abc import Iterator
from itertools import combinations
from operator import itemgetter
from typing import Any

from .site_join import compatible_references, literal_alleles
from .tabix_calls import TabixCalls

Record = dict[str, Any]
Key = tuple[int, str, str]
Matches = dict[str, list[tuple[int, Record]]]


def _ordered(reader: TabixCalls, label: str, name: str, start: int, end: int):
    previous = 0
    for row in reader.rows(name, start, end):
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
        for ix, _, key in literal_alleles(
            pos, row["ref"].upper(), row["alts"], trim=trim
        ):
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
    aliases = {label: reader.aliases(chrom) for label, reader in readers.items()}
    streams = []
    for label, reader in readers.items():
        reader.check()
        streams.extend(
            _ordered(reader, label, contig, start, end) for contig in aliases[label]
        )
    for (pos, ref, alt), matches in _groups(streams, start, end, trim):
        if trim:
            _validate_padding(matches)
        samples = {}
        stop = pos + len(ref) - 1
        for label, reader in readers.items():
            pairs = matches.get(label, [])
            group = reader.group(
                chrom, pos, stop, [row for _, row in pairs], aliases[label]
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
        # A consumer can stop after any result. Check even a buffered row
        # after resuming, before returning it from a replaced VCF or index.
        for reader in readers.values():
            reader.check()
        yield {"chrom": chrom, "pos": pos, "ref": ref, "alt": alt, "samples": samples}
    for reader in readers.values():
        reader.check()
