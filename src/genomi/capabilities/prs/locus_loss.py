"""Marginalize exact score histograms over the losses containing each locus."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import combinations
from math import comb

import numpy as np


def blocks(effects: list[tuple[int, bool]]) -> Iterator[range]:
    """Partition at edges where losing both endpoints has no joint effect."""
    start = 0
    for i, (_, connected) in enumerate(effects):
        if i and not connected:
            yield range(start, i)
            start = i
    yield range(start, len(effects))


def can_factor(effects: list[tuple[int, bool]], largest: int, span: int) -> bool:
    """Bound local masks and array work before expanding any component."""
    work = masks = 0
    for group in blocks(effects):
        for d in range(1, min(len(group), largest) + 1):
            count = comb(len(group), d)
            masks += count
            # Each mask can shift the outside histogram for k-d remaining
            # losses. Recombining a mask updates its d participating loci.
            work += count * sum((k * span + 1) * (2 * k + 1 + d) for k in range(largest - d + 1))
            if masks > 100_000 or work > 4_000_000_000:
                return False
    return True


Shift = tuple[tuple[int, ...], int, int]


def _shifts(group: range, offsets: list[int], effects: list[tuple[int, bool]], largest: int) -> list[Shift]:
    shifts = []
    for d in range(1, min(len(group), largest) + 1):
        for mask in combinations(group, d):
            gaps = sum(effects[i][0] for i in mask) - sum(b == a + 1 and effects[b][1] for a, b in zip(mask, mask[1:]))
            shifts.append((mask, gaps, sum(offsets[i] for i in mask)))
    return shifts


def _divide(hist: list[np.ndarray], shifts: list[Shift], degree: int) -> list[np.ndarray]:
    """The empty mask has coefficient one. Subtract nonempty masks by ascending loss count."""
    outside = []
    for k in range(degree + 1):
        row = hist[k].copy()
        for mask, gaps, offset in shifts:
            d = len(mask)
            if d > k:
                break
            prev = outside[k - d]
            row[d + gaps : d + gaps + len(prev), offset : offset + prev.shape[1]] -= prev
        outside.append(row)
    return outside


def attributed_rows(
    hist: list[np.ndarray],
    changes: list[int],
    effects: list[tuple[int, bool]],
    gap_change: int,
    counts: list[int],
) -> Iterator[tuple[int, int, np.ndarray]]:
    """Divide out a linked block once, then reinsert its masks by membership.

    Each nonempty local mask shifts the outside polynomial in three axes:
    lost count, gap delta, and score. The empty mask has coefficient one,
    so subtraction in ascending count order recovers the outside rows.
    Only the requested final gap slice needs to be reassembled.
    """
    minimum = min(changes)
    offsets = [v - minimum for v in changes]
    largest = max(counts)
    for group in blocks(effects):
        shifts = _shifts(group, offsets, effects, largest)
        outside = _divide(hist, shifts, largest - 1)
        for k in counts:
            rows = {i: np.zeros(hist[k].shape[1], dtype=np.int64) for i in group}
            for mask, gaps, offset in shifts:
                remaining = k - len(mask)
                if remaining < 0:
                    break
                if abs(gap_change - gaps) > remaining:
                    continue
                part = outside[remaining][remaining + gap_change - gaps]
                for i in mask:
                    rows[i][offset : offset + len(part)] += part
            for i, row in rows.items():
                yield i, k, row
