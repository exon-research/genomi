"""Immutable, row-addressable storage for GenotypeBatch GT and phase arrays."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np


def _integer(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _selection(rows: Sequence[int] | np.ndarray | None, size: int) -> slice | np.ndarray:
    if rows is None:
        return slice(None)
    if not isinstance(rows, np.ndarray):
        if not isinstance(rows, Sequence) or not all(_integer(i) for i in rows):
            raise ValueError("Select a sequence of integer record indices.")
        # Inferred NumPy dtypes can promote mixed signed and unsigned indices to floats.
        try:
            rows = np.fromiter(rows, dtype=np.intp, count=len(rows))
        except OverflowError as exc:
            raise IndexError("Record index out of range.") from exc
    if rows.ndim != 1 or rows.dtype.kind not in "iu" or np.ma.is_masked(rows):
        raise ValueError("Select a sequence of integer record indices.")
    if rows.size and (int(rows.min()) < 0 or int(rows.max()) >= size):
        raise IndexError("Record index out of range.")
    return rows


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class PackedCalls:
    """Store copies in original sample order, with no inference across rows."""

    shape: tuple[int, int, int]
    _data: bytes
    _dtype: np.dtype
    _phased: bool | None = None

    @classmethod
    def from_diploid(cls, bits: np.ndarray, samples: int, phased: bool) -> PackedCalls:
        """Take complete, biallelic GT pairs packed most significant bit first."""
        if not _integer(samples) or samples < 1 or not isinstance(phased, (bool, np.bool_)):
            raise ValueError("Supply a positive sample count and a boolean phase flag.")
        samples = int(samples)
        if np.ma.is_masked(bits):
            raise ValueError("Packed GT requires complete calls.")
        bits = np.asarray(bits)
        if bits.ndim != 2 or bits.dtype != np.uint8 or bits.shape[1] != (samples + 3) // 4:
            raise ValueError("Supply one uint8 row of packed GT pairs per record.")
        unused = (-2 * samples) % 8
        if unused and (bits[:, -1] & ((1 << unused) - 1)).any():
            raise ValueError("Unused GT bits must be zero.")
        return cls((len(bits), samples, 2), bits.tobytes(), bits.dtype, bool(phased))

    @classmethod
    def from_arrays(cls, gt: np.ndarray, phase: np.ndarray) -> PackedCalls:
        """Snapshot integer GT and separator codes, including missing and padded slots."""
        if np.ma.is_masked(gt) or np.ma.is_masked(phase):
            raise ValueError("Use explicit GT and phase codes for missing and padded copies.")
        gt, phase = np.asarray(gt), np.asarray(phase)
        if (
            gt.ndim != 3 or gt.shape != phase.shape or not all(gt.shape[1:])
            or gt.dtype.kind not in "iu" or phase.dtype.kind not in "iu"
        ):
            raise ValueError("Expected matching integer arrays of records by samples by copies.")
        records, samples, copies = gt.shape
        low, high = int(gt.min(initial=0)), int(gt.max(initial=0))
        if copies == 2 and low >= 0 and high <= 1:
            sep = int(phase[0, 0, 1]) if records else 0
            if sep in (0, 1) and (phase[..., 0] == -1).all() and (phase[..., 1] == sep).all():
                bits = np.packbits(gt.reshape(records, samples * 2), axis=1, bitorder="big")
                return cls.from_diploid(bits, samples, bool(sep))

        if low < -2 or high > np.iinfo(np.int32).max:
            raise ValueError("Invalid GT allele index.")
        phase_low = int(phase.min(initial=0))
        if phase_low < -2 or int(phase.max(initial=0)) > 1:
            raise ValueError("Invalid phase code.")
        if low == -2 or phase_low == -2:
            padding = gt == -2
            if not np.array_equal(padding, phase == -2) or (
                padding[..., :-1] & ~padding[..., 1:]
            ).any():
                raise ValueError("GT and phase must use matching trailing padding.")
        if (phase[..., 1:] == -1).any():
            raise ValueError("Only the first copy can omit its separator.")

        # Offset both alphabets by two. The low two bits hold the separator.
        dtype = np.min_scalar_type(((high + 2) << 2) | 3)
        if dtype.itemsize > 4:
            # At the int32 limit a five-byte pair is smaller than a uint64 code.
            codes = np.empty(gt.shape, dtype=[("gt", np.int32), ("phase", np.int8)])
            codes["gt"], codes["phase"] = gt, phase
        else:
            codes = np.add(gt, 2, dtype=dtype, casting="unsafe")
            codes <<= 2
            codes |= np.add(phase, 2, dtype=np.uint8, casting="unsafe")
        return cls(gt.shape, codes.tobytes(), codes.dtype)

    @property
    def nbytes(self) -> int:
        """Number of bytes in the stored array payload."""
        return len(self._data)

    @property
    def uniform_phased(self) -> bool | None:
        """Separator flag for the two-bit view. None when that view is unavailable."""
        return self._phased

    @property
    def bits(self) -> np.ndarray | None:
        """Read-only big-endian GT bits with per-row byte padding, or None for general calls."""
        if self._phased is None:
            return None
        records, samples, _ = self.shape
        return np.frombuffer(self._data, dtype=np.uint8).reshape(records, (samples + 3) // 4)

    def unpack(
        self, rows: Sequence[int] | np.ndarray | None = None
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return fresh GT and phase arrays in the requested zero-based record order."""
        selection = _selection(rows, self.shape[0])
        bits = self.bits
        if bits is not None:
            samples = self.shape[1]
            pairs = np.unpackbits(bits[selection], axis=1, count=2 * samples, bitorder="big")
            gt = pairs.reshape(len(pairs), samples, 2).astype(np.int32)
            phase = np.empty(gt.shape, dtype=np.int8)
            phase[:] = (-1, self._phased)
            return gt, phase

        codes = np.frombuffer(self._data, dtype=self._dtype).reshape(self.shape)[selection]
        if codes.dtype.fields:
            return codes["gt"].copy(), codes["phase"].copy()
        gt = np.empty(codes.shape, dtype=np.int32)
        phase = np.empty(codes.shape, dtype=np.int8)
        np.right_shift(codes, 2, out=gt)
        np.bitwise_and(codes, 3, out=phase)
        gt -= 2
        phase -= 2
        return gt, phase
