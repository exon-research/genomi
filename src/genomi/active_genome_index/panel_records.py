"""Filter indexed VCF rows before projecting sample fields for genotype matrices."""

from __future__ import annotations

from collections.abc import Iterator

from contextlib import closing

import numpy as np

from .indexed_vcf import IndexedVCF
from .panel_positions import windows


def region_records(
    reader: IndexedVCF,
    name: str,
    start: int,
    stop: int,
    columns: tuple[int, ...] | None,
    sites: frozenset[int] | None,
) -> Iterator[list[str]]:
    """Stream selected raw records, closing each cursor as its window ends."""
    if sites is not None and not sites:
        return
    regions = ((start, stop),) if sites is None else windows(sites)
    for left, right in regions:
        with closing(reader.lines(name, left, right)) as stream:
            yield from _records(reader, stream, name, left, right, columns, sites)


def _records(
    reader: IndexedVCF,
    lines: Iterator[str],
    name: str,
    start: int,
    stop: int,
    columns: tuple[int, ...] | None,
    positions: frozenset[int] | None,
):
    width = len(reader.samples)
    take = np.asarray(columns, dtype=np.intp) if columns is not None else None
    prefix = name + "\t"
    for raw in lines:
        # Inspect the small prefix before copying or counting any sample data.
        limit = raw.find("\t", len(prefix))
        if limit < 0 or not raw.startswith(prefix):
            raise ValueError("Expected a placed VCF record on the selected contig.")
        pos = reader.position(name, raw[len(prefix) : limit])
        # Tabix can return an upstream record spanning more than one window.
        if not start <= pos <= stop or (positions is not None and pos not in positions):
            continue
        row = raw.split("\t", 9)
        if len(row) != 10 or row[9].count("\t") != width - 1:
            raise ValueError("Indexed VCF record disagrees with sample count.")
        if row[3] in {"", "."} or (
            row[4] != "." and any(a in {"", "."} for a in row[4].split(","))
        ):
            raise ValueError("Invalid VCF REF or ALT field.")
        if take is not None:
            row[9] = _select_samples(row[9], width, take)
        yield row


def _select_samples(values: str, width: int, columns: np.ndarray) -> str:
    """Project equally sized fields as bytes, preserving the exact sample text."""
    stride, extra = divmod(len(values) + 1, width)
    # The caller counted all tabs. Check their positions too, so a short
    # field next to a longer one cannot shift a sample into another column.
    if (
        not extra
        and values.isascii()
        and values[stride - 1 :: stride].count("\t") == width - 1
    ):
        cells = np.frombuffer((values + "\t").encode("ascii"), dtype=f"V{stride}")
        return cells[columns].tobytes()[:-1].decode("ascii")
    fields = values.split("\t")
    return "\t".join(fields[c] for c in columns)
