"""Lossless genotype batches for repeated access to selected rows."""

from __future__ import annotations

import zlib
from dataclasses import dataclass, field, fields

import numpy as np

from .genotype_matrix import GenotypeBatch, PanelSites, _decode, _diploid, site_columns
from .packed_calls import PackedCalls
from .panel_records import _select_samples

try:
    from ._panel_fields import diploid_bits as _diploid_bits
except ImportError:
    _diploid_bits = None


@dataclass(frozen=True, eq=False)
class PackedGenotypeBatch(PanelSites):
    """Site columns and compact calls in the original record and sample order.

    Read gt, phase = batch.calls.unpack([0, 3]) to expand just two rows.
    Use batch.unpack() for all fields, including FORMAT text and dosage.
    """

    calls: PackedCalls
    _text: bytes | None = field(repr=False)
    _allele_count: np.ndarray = field(repr=False)

    def unpack(self) -> GenotypeBatch:
        """Restore an independent regular batch, including the selected FORMAT fields."""
        gt, phase = self.calls.unpack()
        if self._text is None:
            # The direct encoder accepts only canonical GT-only diploids.
            cells = np.empty((*gt.shape[:2], 4), dtype=np.uint8)
            cells[:, :, ::2] = gt + 48
            cells[:, :, 1] = phase[:, :, 1] * 77 + 47
            cells[:, :, 3] = 9
            values = tuple(row.tobytes()[:-1].decode("ascii") for row in cells)
        else:
            values = tuple(zlib.decompress(self._text).decode().split("\n"))
        return GenotypeBatch(
            *_copy_sites(self), gt, phase, values, self._allele_count.copy()
        )


def _copy_sites(batch: PanelSites):
    # A changed ALT can turn a placeholder into a called allele. Keep every
    # expanded view independent of the saved evidence and of its siblings.
    values = (getattr(batch, f.name) for f in fields(PanelSites))
    return tuple(v.copy() if isinstance(v, np.ndarray) else v for v in values)


def _save(values: tuple[str, ...]) -> bytes:
    return zlib.compress("\n".join(values).encode(), level=1)


def pack_batch(batch: GenotypeBatch) -> PackedGenotypeBatch:
    return PackedGenotypeBatch(
        *_copy_sites(batch),
        PackedCalls.from_arrays(batch.gt, batch.phase),
        _save(batch._values),
        batch._allele_count.copy(),
    )


def _portable(values: tuple[str, ...], width: int) -> PackedCalls | None:
    if not all(len(v) == 4 * width - 1 and v.isascii() for v in values):
        return None
    cells = _diploid(list(values), width)
    if cells is None:
        return None
    sep = cells[:, :, 1]
    copies = cells[:, :, ::2]
    if not (sep == sep[0, 0]).all() or copies.min() < 48 or copies.max() > 49:
        return None
    bits = np.packbits(copies.reshape(len(values), -1) & 1, axis=1)
    return PackedCalls.from_diploid(bits, width, bool(sep[0, 0] == 124))


class PackedProjection:
    """Keep skipped sample text only for bounded, direct native GT projection."""

    def __init__(self, width: int, columns: tuple[int, ...]):
        self.width = width
        self.columns = columns
        self.take = np.asarray(columns, dtype=np.intp)
        # Bound buffered source text to four times the selected diploid size.
        self.direct = _diploid_bits is not None and width <= 4 * len(columns)
        self.deferred = False

    def project(self, rows: list[list[str]], row: list[str]) -> None:
        """Project immediately once any row rules out fixed-width native packing."""
        if not rows:
            self.deferred = self.direct
        if self.deferred:
            if (
                row[8] == "GT"
                and len(row[9]) == 4 * self.width - 1
                and row[9].isascii()
            ):
                return
            for previous in rows:
                previous[9] = _select_samples(previous[9], self.width, self.take)
            self.deferred = False
        row[9] = _select_samples(row[9], self.width, self.take)


def packed_batch(
    rows: list[list[str]],
    samples: tuple[str, ...],
    projection: PackedProjection | None,
) -> PackedGenotypeBatch:
    """Project selected columns before interpreting GT. Preserve noncanonical text."""
    sites, formats, values, counts = site_columns(rows, samples)
    n = len(samples)
    deferred = projection if projection is not None and projection.deferred else None
    simple = all(fmt == "GT" for fmt in formats) and counts.min() >= 2
    if simple and _diploid_bits is not None:
        encoded = (
            _diploid_bits(values, deferred.width, deferred.columns)
            if deferred is not None
            else _diploid_bits(values, n, None)
        )
        if encoded is not None:
            data, phased = encoded
            bits = np.frombuffer(data, np.uint8).reshape(len(rows), -1)
            calls = PackedCalls.from_diploid(bits, n, phased)
            return PackedGenotypeBatch(*sites, calls, None, counts)
    if deferred is not None:
        values = tuple(
            _select_samples(v, deferred.width, deferred.take) for v in values
        )
    if simple and (calls := _portable(values, n)) is not None:
        return PackedGenotypeBatch(*sites, calls, None, counts)
    gt, phase = _decode(formats, values, counts, n, None)
    return PackedGenotypeBatch(
        *sites, PackedCalls.from_arrays(gt, phase), _save(values), counts
    )
