"""Resolve reported diploid copy order over one selection of indexed VCF rows."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from .genotype_matrix import GenotypeBatch
from .phase_sets import Phase, diploid_links, diploid_orientations
from .sample_fields import format_keys


@dataclass(frozen=True, eq=False)
class PhaseBlocks(GenotypeBatch):
    """A genotype batch with block and offset matrices indexed by record and sample.

    Within this result, equal nonnegative block IDs link calls in the same
    sample. A GT slot k (0 or 1) corresponds to copy k ^ offset within that
    block. The orientation of each block is arbitrary. Different blocks can
    flip independently. Raw GT and phase retain their original slot order.

    Negative block values have offset -1. UNLINKED includes singletons,
    unphased GT and explicit missing phase sets. CONFLICT marks a component
    with contradictory copy orders. UNSUPPORTED marks phase annotations we
    cannot interpret. INCOMPLETE includes absent GT and called placeholders.
    NON_DIPLOID marks complete calls with a different ploidy.
    """

    block: np.ndarray
    offset: np.ndarray

    UNLINKED = -1
    CONFLICT = -2
    UNSUPPORTED = -3
    INCOMPLETE = -4
    NON_DIPLOID = -5


def _assign_blocks(rows: PhaseBlocks) -> None:
    rows.block[rows.ploidy != 2] = rows.NON_DIPLOID
    rows.block[~rows.called] = rows.INCOMPLETE
    fields = rows.fields("GT", "PS", "PSL", "PSO")
    # For an omitted trailing value preserve the FORMAT declaration. Only
    # records without either PS or PSL can share the implicit phase set.
    keys = {
        fmt: set(format_keys(fmt)) & {"PS", "PSL", "PSO"} for fmt in set(rows.formats)
    }

    def phases(column: int) -> Iterator[Phase | None]:
        for i, fmt in enumerate(rows.formats):
            if rows.block[i, column] != rows.UNLINKED:
                yield None
                continue
            sample = {key: fields[key][i, column] or "" for key in keys[fmt]}
            links = diploid_links(fields["GT"][i, column], sample)
            if isinstance(links, str):
                rows.block[i, column] = rows.UNSUPPORTED
                yield None
            else:
                yield links

    width = len(rows.samples)
    for j in range(width):
        groups, offsets = diploid_orientations(phases(j))
        for i, (root, offset) in enumerate(zip(groups, offsets, strict=True)):
            if offset < 0:
                rows.block[i, j] = rows.CONFLICT
            elif i != root:
                # A root has a comparable copy only once it has another member.
                rows.block[i, j] = rows.block[root, j] = root * width + j
                rows.offset[i, j], rows.offset[root, j] = offset, 0


def collect_phase_blocks(
    batches: Iterator[GenotypeBatch],
    chrom: str,
    samples: tuple[str, ...],
    max_calls: int,
) -> PhaseBlocks:
    """Keep source evidence in row order, padding only after bounding the selection."""
    parts = []
    count, copies = 0, 2
    for batch in batches:
        count += len(batch.pos)
        copies = max(copies, batch.gt.shape[2])
        if count * len(samples) * copies > 2 * max_calls:
            raise ValueError(
                "Phase blocks exceed max_calls. Select fewer samples or positions."
            )
        parts.append(batch)

    def vector(name: str, dtype=object) -> np.ndarray:
        if not parts:
            return np.empty(0, dtype=dtype)
        return np.concatenate([getattr(part, name) for part in parts])

    shape = (count, len(samples))
    gt = np.full((*shape, copies), -2, dtype=np.int32)
    phase = np.full(gt.shape, -2, dtype=np.int8)
    start = 0
    for part in parts:
        end = start + len(part.pos)
        gt[start:end, :, : part.gt.shape[2]] = part.gt
        phase[start:end, :, : part.phase.shape[2]] = part.phase
        start = end
    result = PhaseBlocks(
        chrom,
        samples,
        vector("pos", np.int64),
        vector("ids"),
        vector("ref"),
        vector("alt"),
        vector("qual"),
        vector("filters"),
        vector("info"),
        vector("formats"),
        gt,
        phase,
        tuple(raw for part in parts for raw in part._values),
        vector("_allele_count", np.intp),
        np.full(shape, PhaseBlocks.UNLINKED, dtype=np.intp),
        np.full(shape, -1, dtype=np.int8),
    )
    parts.clear()
    if count:
        _assign_blocks(result)
    return result
