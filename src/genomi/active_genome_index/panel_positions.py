"""Select exact, one-based VCF record positions before decoding sample fields."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from hashlib import sha256
from numbers import Integral
from typing import TypeAlias

from ..coordinates import chromosome_key
from .indexed_vcf import MAX_POS

Positions: TypeAlias = Iterable[int] | Mapping[str | int, Iterable[int]]
Targets: TypeAlias = dict[str, frozenset[int]]


def _chromosome(value: object) -> str:
    if (
        isinstance(value, bool)
        or not isinstance(value, (str, Integral))
        or not str(value).strip()
        or any(c.isspace() for c in str(value))
        or str(value) in {".", "chr"}
    ):
        raise ValueError("Supply a chromosome name.")
    return str(value)


def region(chrom: str | int | None, start: int, end: int | None) -> tuple[int, int]:
    stop = MAX_POS if end is None else end
    if not all(
        isinstance(x, Integral) and not isinstance(x, bool) for x in (start, stop)
    ):
        raise ValueError("Use one-based inclusive integer coordinates.")
    start, stop = int(start), int(stop)
    if not 1 <= start <= stop <= MAX_POS:
        raise ValueError("Use one-based inclusive integer coordinates.")
    if chrom is None and (start != 1 or end is not None):
        raise ValueError("Provide a chromosome with coordinate limits.")
    if chrom is not None:
        _chromosome(chrom)
    return start, stop


def targets(
    chrom: str | int | None, start: int, stop: int, positions: Positions | None
) -> Targets | None:
    """Consume iterators once. Positions select records without ordering or replicating them."""
    if positions is None:
        return None
    if isinstance(positions, Mapping):
        if chrom is not None:
            raise ValueError(
                "Omit chrom when supplying a chromosome to positions mapping."
            )
        entries = positions.items()
    elif chrom is not None:
        entries = ((chrom, positions),)
    else:
        raise ValueError(
            "Provide a chromosome or a mapping of chromosome to positions."
        )
    groups: Targets = {}
    # Different iterables can share a cursor, and one data source can wrap
    # its cursor in a fresh generator each time. Snapshot each identity once.
    # Hold a strong reference alongside its id to prevent id reuse.
    seen: dict[int, tuple[Iterable[int], frozenset[int]]] = {}
    for key, values in entries:
        name = chromosome_key(_chromosome(key))
        if isinstance(values, (str, bytes, bytearray, Mapping)):
            raise ValueError("Supply a collection of one-based integer positions.")
        if id(values) not in seen:
            try:
                it = iter(values)
            except TypeError as exc:
                raise ValueError(
                    "Supply an iterable of one-based integer positions."
                ) from exc
            if id(it) not in seen:
                seen[id(it)] = it, _positions(it, start, stop)
            seen[id(values)] = values, seen[id(it)][1]
        group = seen[id(values)][1]
        if group:
            groups[name] = groups[name] | group if name in groups else group
    return groups


def _positions(values: Iterator[int], start: int, stop: int) -> frozenset[int]:
    def checked(value: int) -> int:
        if (
            not isinstance(value, Integral)
            or isinstance(value, bool)
            or not start <= int(value) <= stop
        ):
            raise ValueError(
                "Use one-based integer positions within the selected region."
            )
        return int(value)

    return frozenset(map(checked, values))


def windows(positions: frozenset[int]) -> Iterator[tuple[int, int]]:
    """Share one cursor for nearby loci. Skip long gaps between tabix queries."""
    ordered = iter(sorted(positions))
    first = last = next(ordered)
    for pos in ordered:
        # Tabix linear index windows cover 16 Ki bases. This only affects I/O.
        if pos - last > 1 << 14:
            yield first, last
            first = pos
        last = pos
    yield first, last


def receipt(groups: Targets) -> dict:
    """Fingerprint the selection, including targets with no corresponding record."""
    digest = sha256()
    for key in sorted(groups):
        for pos in sorted(groups[key]):
            digest.update(f"{key}\t{pos}\n".encode())
    return {
        "basis": "one_based_vcf_pos",
        "count": sum(map(len, groups.values())),
        "sha256": digest.hexdigest(),
    }
