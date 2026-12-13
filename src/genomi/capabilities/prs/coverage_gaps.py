"""Count loss subsets by the change in the number of unresolved regions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass(frozen=True)
class GapLayout:
    unresolved_loci: int
    initial_gaps: int
    # Each matched locus contributes a signed gap increment, with a
    # correction if the preceding linked locus is also lost.
    effects: list[tuple[int, bool]]


def gap_layout(matched: list[dict[str, Any]], unresolved: list[dict[str, Any]], distance: int) -> GapLayout | None:
    """Order *all* score anchors so a pre-existing no-call remains a gap."""
    sites = sorted(
        (r["chrom"], r["pos"], missing) for rows, missing in ((matched, False), (unresolved, True)) for r in rows
    )
    linked = [False]
    for (chrom, pos, _), (other, end, _) in zip(sites, sites[1:]):
        if chrom == other and pos == end:
            return None
        linked.append(chrom == other and end - pos <= distance)
    linked.append(False)
    effects = []
    gaps = 0
    for i, (_, _, missing) in enumerate(sites):
        left = linked[i] and sites[i - 1][2]
        right = linked[i + 1] and sites[i + 1][2]
        if missing:
            gaps += int(not left)
        else:
            effects.append((1 - left - right, linked[i] and not left))
    return GapLayout(len(unresolved), gaps, effects)


def conditional_histograms(changes: list[int], largest: int, effects: list[tuple[int, bool]]) -> list[np.ndarray]:
    """Rows at loss size k represent gap-count changes -k through k.

    On each chromosome the missing sites form paths. Components equal
    missing vertices minus edges with two missing endpoints. Edges touching
    the original gaps are already included in the single-site effect.
    """
    minimum = min(changes, default=0)
    span = max(changes, default=0) - minimum
    hist = [np.zeros((2 * k + 1, k * span + 1), dtype=np.int64) for k in range(largest + 1)]
    hist[0][0, 0] = 1
    ending = [None] * (largest + 1)
    for i, (change, (delta, connected)) in enumerate(zip(changes, effects, strict=True)):
        offset = change - minimum
        save = i + 1 < len(effects) and effects[i + 1][1]
        for k in range(min(i + 1, largest), 0, -1):
            prev = hist[k - 1]
            target = np.zeros_like(hist[k]) if save else hist[k]
            cols = slice(offset, offset + prev.shape[1])
            start = 1 + delta
            stop = start + len(prev)
            target[start:stop, cols] += prev
            if connected and k > 1:
                # Lost neighbours create one shared edge, counted on the right.
                target[start:stop, cols] -= ending[k - 1]
                target[start - 1 : stop - 1, cols] += ending[k - 1]
            if save:
                ending[k] = target
                hist[k] += target
    return hist
