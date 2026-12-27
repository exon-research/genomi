"""Project selected sample text on original or aligned record and sample axes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from .sample_fields import format_keys

if TYPE_CHECKING:
    from .genotype_matrix import GenotypeBatch


def format_projection(
    batch: GenotypeBatch | None,
    names: tuple[str, ...],
    shape: tuple[int, int],
    rows: np.ndarray | None = None,
    take: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """Read only selected FORMAT cells and place them on the requested axes."""
    validate_field_names(names)
    result = {name: np.full(shape, None, dtype=object) for name in names}
    if batch is None or not shape[1]:
        return result
    # FORMAT can change between adjacent records. Reuse the column map
    # within this call only. Never cache sample text across batches.
    layouts = {}
    single = len(batch.samples) == 1
    selected = None if take is None else take.tolist()
    for i, (fmt, raw) in enumerate(zip(batch.formats, batch._values, strict=True)):
        if fmt not in layouts:
            columns = [
                (k, result[key])
                for k, key in enumerate(format_keys(fmt))
                if key in result
            ]
            layouts[fmt] = columns, columns[-1][0] + 1 if columns else 0
        columns, limit = layouts[fmt]
        if not columns:
            continue
        row = i if rows is None else int(rows[i])
        samples = (raw,) if single else raw.split("\t")
        wanted = samples if selected is None else map(samples.__getitem__, selected)
        for j, sample in enumerate(wanted):
            cells = sample.split(":", limit)
            for k, target in columns:
                if k >= len(cells):
                    break
                target[row, j] = cells[k]
    return result


def validate_field_names(names: tuple[str, ...]) -> None:
    if not names:
        raise ValueError("Supply at least one FORMAT key.")
    for name in names:
        if not isinstance(name, str) or not name or ":" in name or name == ".":
            raise ValueError("Supply one FORMAT key per argument.")
        format_keys(name)
    if len(set(names)) != len(names):
        raise ValueError("Supply distinct FORMAT keys.")
