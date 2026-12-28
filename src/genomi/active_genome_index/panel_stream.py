"""Decode a caller's live pysam records with the indexed panel's matrix semantics."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import chain
from typing import TYPE_CHECKING

import numpy as np

from .genotype_matrix import GenotypeBatch, genotype_batch
from .indexed_vcf import vcf_layout
from .packed_batch import PackedGenotypeBatch, PackedProjection, packed_batch
from .panel_records import projected_row, selected_columns

if TYPE_CHECKING:
    from pysam import VariantRecord


def decode_records(
    records: Iterable[VariantRecord],
    build: str,
    selection: tuple[str, ...] | None,
    size: int,
    *,
    packed: bool = False,
) -> Iterator[GenotypeBatch | PackedGenotypeBatch]:
    """Snapshot each row before asking the caller for another record."""
    import pysam

    source = iter(records)
    try:
        first = next(source)
    except StopIteration:
        return
    if not isinstance(first, pysam.VariantRecord):
        raise TypeError("Expected pysam VariantRecord objects from one header.")
    header = first.header
    text = str(header)
    _, names, bounds = vcf_layout(text.splitlines(), build)
    columns = selected_columns(names, selection)
    take = None if packed or columns is None else np.asarray(columns, dtype=np.intp)
    projection = (
        PackedProjection(len(names), columns)
        if packed and columns is not None
        else None
    )
    samples = selection or names
    rows: list[list[str]] = []

    def batch() -> GenotypeBatch | PackedGenotypeBatch:
        if str(header) != text:
            raise ValueError("The pysam header changed during decoding.")
        result = (
            packed_batch(rows, samples, projection)
            if packed
            else genotype_batch(rows, samples)
        )
        rows.clear()
        return result

    for rec in chain((first,), source):
        if not isinstance(rec, pysam.VariantRecord):
            raise TypeError("Expected pysam VariantRecord objects from one header.")
        if (
            rec.header is not header
            or len(header.samples) != len(names)
            or len(rec.samples) != len(names)
        ):
            raise ValueError("Use records from one unchanged pysam header.")
        raw = str(rec).removesuffix("\n")
        if "\n" in raw or "\r" in raw:
            raise ValueError("Expected a single VCF row per record.")
        row = projected_row(raw, len(names), take, bounds)
        if rows and row[0] != rows[0][0]:
            yield batch()
        if projection is not None:
            projection.project(rows, row)
        rows.append(row)
        if len(rows) == size:
            yield batch()
    if rows:
        yield batch()
