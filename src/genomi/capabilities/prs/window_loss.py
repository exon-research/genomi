"""Exact contiguous assay-window losses under a genome-wide gap condition."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import combinations
from math import comb

import numpy as np

from .locus_loss import _divide, _shifts, blocks

Plan = list[tuple[range, list[range]]]


def window_plan(
    chromosomes: list[str], effects: list[tuple[int, bool]], width: int, largest: int, span: int
) -> Plan | None:
    """Windows are consecutive measured targets. Gap links use the full panel."""
    groups = [group for group in blocks(effects) for _ in group]
    degree = largest - width
    work = masks = 0
    plan = []
    for start in range(len(groups) - width + 1):
        window = range(start, start + width)
        if chromosomes[start] != chromosomes[window[-1]]:
            continue
        touching = list(dict.fromkeys(groups[i] for i in window))
        for group in touching:
            for d in range(1, min(len(group), degree) + 1):
                count = comb(len(group), d)
                masks += count
                work += count * sum((k * span + 1) * (2 * k + 1) for k in range(degree - d + 1))
        free = sum(map(len, touching)) - width
        for d in range(min(free, degree) + 1):
            count = comb(free, d)
            masks += count
            work += count * sum(k * span + 1 for k in range(degree - d + 1))
        if masks > 100_000 or work > 4_000_000_000:
            return None
        plan.append((window, touching))
    return plan


def window_rows(
    hist: list[np.ndarray],
    changes: list[int],
    effects: list[tuple[int, bool]],
    gap_change: int,
    counts: list[int],
    plan: Plan,
) -> Iterator[tuple[int, int, np.ndarray]]:
    minimum = min(changes)
    offsets = [v - minimum for v in changes]
    for window, touching in plan:
        # Divide out every block touched. Only the flanks of the window
        # can be optional inside this union. Edges never cross its boundary.
        degree = max(counts) - len(window)
        outside = hist
        free = []
        for group in touching:
            outside = _divide(outside, _shifts(group, offsets, effects, degree), degree)
            free.extend(i for i in group if i not in window)
        rows = {k: np.zeros(hist[k].shape[1], dtype=np.int64) for k in counts}
        for d in range(min(len(free), degree) + 1):
            for extra in combinations(free, d):
                mask = set(window).union(extra)
                gaps = sum(effects[i][0] - int(effects[i][1] and i - 1 in mask) for i in mask)
                offset = sum(offsets[i] for i in mask)
                for k, row in rows.items():
                    remaining = k - len(mask)
                    if abs(gap_change - gaps) <= remaining:
                        part = outside[remaining][remaining + gap_change - gaps]
                        row[offset : offset + len(part)] += part
        for k, row in rows.items():
            yield window.start, k, row
