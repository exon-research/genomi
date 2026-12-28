"""Decode one batch of selected VCF columns to sample-aligned NumPy arrays."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from dataclasses import dataclass, field

import numpy as np

from .format_projection import format_projection
from .numeric_format import NumericField, numeric_projection
from .observations import is_non_ref_placeholder
from .sample_fields import allele_cardinality, format_keys, genotype_tokens

if TYPE_CHECKING:
    from .packed_batch import PackedGenotypeBatch

try:
    from ._panel_fields import genotypes as _genotypes
except ImportError:
    _genotypes = None

_MISSING = -1
_PAD = -2
# For short GTs, operate on the sample matrix one copy at a time. Use a
# contiguous reduction for wide calls to bound the number of strided passes.
_SHORT_GT = 4
_GT = re.compile(r"[/|]?(?:[0-9]+|\.)(?:[/|](?:[0-9]+|\.))*")
_COPY = re.compile(r"([/|]?)([0-9]+|\.)")
_PHASE = {"": -1, "/": 0, "|": 1}


@dataclass
class PaddedCallLimit:
    """Bound all selected calls at their widest GT, including earlier batches."""

    max_calls: int
    calls: int = 0
    copies: int = 2

    def include(self, *, calls: int = 0, copies: int = 0) -> None:
        self.calls += calls
        self.copies = max(self.copies, copies)
        if self.calls * self.copies > 2 * self.max_calls:
            raise ValueError(
                "Padded genotypes exceed max_calls. Select fewer samples or positions."
            )


@dataclass(frozen=True, eq=False)
class PanelSites:
    """Site columns in VCF order, common to compact and expanded batches."""

    chrom: str
    samples: tuple[str, ...]
    pos: np.ndarray
    ids: np.ndarray
    ref: np.ndarray
    alt: np.ndarray
    qual: np.ndarray
    filters: np.ndarray
    info: np.ndarray
    formats: np.ndarray


@dataclass(frozen=True, eq=False)
class GenotypeBatch(PanelSites):
    """Records by samples, in original row order and requested sample order.

    gt[row, sample, copy] holds the VCF allele index (0 = REF), -1 for an
    explicit missing allele or -2 for padding. No GT means all padding.
    phase uses the same shape with 1 for |, 0 for /, -1 where the first
    indicator was omitted and -2 for padding. Keep PS, PSL and other phase
    metadata when interpreting order across records. FORMAT and INFO
    strings are as supplied, including any original cohort statistics.
    """

    gt: np.ndarray
    phase: np.ndarray
    _values: tuple[str, ...] = field(repr=False)
    _allele_count: np.ndarray = field(repr=False)

    def pack(self) -> PackedGenotypeBatch:
        """Snapshot genotype and phase arrays while keeping site and FORMAT evidence."""
        from .packed_batch import pack_batch

        return pack_batch(self)

    @property
    def biallelic(self) -> np.ndarray:
        """Record has exactly one ALT entry. It need not be a sequence allele."""
        return self._allele_count == 2

    @property
    def ploidy(self) -> np.ndarray:
        """Encoded GT slots, including dots. Zero if GT is absent."""
        return encoded_ploidy(self.gt)

    @property
    def called(self) -> np.ndarray:
        """Resolved GT at any ploidy, independent of FILTER and FORMAT/FT."""
        return complete_genotypes(self.gt, self.alt)

    @property
    def phased(self) -> np.ndarray:
        """Multi-copy GT with only phased separators. Check called separately."""
        if self.gt.shape[2] == 2:
            return (
                (self.gt[:, :, 1] != _PAD)
                & (self.phase[:, :, 0] != 0)
                & (self.phase[:, :, 1] == 1)
            )
        return (self.ploidy > 1) & ~(self.phase == 0).any(axis=2)

    def alleles(self) -> np.ndarray:
        """Return original REF and ALT text in an object array shaped like gt.

        Each copy resolves independently. Missing copies, padding and gVCF
        placeholders (<NON_REF> and <*>) are None. Preserve GT order even
        for unphased calls. Check called and phased separately.
        """
        result = np.empty(self.gt.shape, dtype=object)
        rows = zip(self.gt, self.ref, self.alt, strict=True)
        for i, (gt, ref, alt) in enumerate(rows):
            labels: list[str | None] = [ref]
            if alt != ".":
                labels.extend(
                    None if is_non_ref_placeholder(a) else a for a in alt.split(",")
                )
            if gt.min() < _PAD or gt.max() >= len(labels):
                raise ValueError("GT allele index outside the VCF allele list.")
            # Map -2 (padding) and -1 (missing) by NumPy negative indexing.
            labels.extend((None, None))
            result[i] = np.asarray(labels, dtype=object)[gt]
        return result

    def dosage(self, allele: int = 1) -> np.ndarray:
        """Count copies of this allele index per record and sample.

        Return NaN for absent or incomplete GT, a called gVCF placeholder,
        or an absent index on that row. Preserve filtered and symbolic calls.
        """
        if (
            isinstance(allele, (bool, np.bool_))
            or not isinstance(allele, (int, np.integer))
            or allele < 0
        ):
            raise ValueError("Supply a nonnegative allele index.")
        values = called_counts(self.gt, self.alt, int(allele))
        values[self._allele_count <= int(allele), :] = np.nan
        return values

    def numeric_fields(
        self, *names: str, max_bytes: int = 1 << 30
    ) -> dict[str, NumericField]:
        """Project explicitly requested scalar or list FORMAT keys as float64.

        field = batch.numeric_fields("DP", "AD")
        depth = field["DP"].values[:, :, 0]
        sizes = field["AD"].lengths

        lengths counts tokens, including dots. Omitted fields have length
        zero. Dots and padding are NaN. The last axis is padded to the
        largest list for that key in this batch, with minimum width one.
        Check the header for each key's units and indexing. No implicit
        filtering or alignment to ALT. Use fields() for original text.

        Non-numeric or non-finite data raise ValueError. max_bytes limits
        the combined values and lengths arrays, excluding parsing scratch.
        """
        return numeric_projection(names, max_bytes, self.gt.shape[:2], self)

    def field(self, name: str) -> np.ndarray:
        """Return one FORMAT field. Preserve literal dots. None means omitted."""
        return self.fields(name)[name]

    def fields(self, *names: str) -> dict[str, np.ndarray]:
        """Read several raw FORMAT fields in one pass over the selected samples.

        Each array is indexed by record and sample, in the same order as gt.
        A missing key or omitted trailing value is None. Explicit dots, lists
        and other text stay as supplied. No implicit numeric conversions.

        values = batch.fields("DP", "AD")
        print(values["DP"], values["AD"])
        """
        return format_projection(self, names, self.gt.shape[:2])


def _copy_counts(
    gt: np.ndarray, allele: int | np.ndarray | None, dtype: type
) -> np.ndarray:
    """Count one allele per row, or all encoded slots when allele is None."""
    compare = np.not_equal if allele is None else np.equal
    target = _PAD if allele is None else allele
    copies = gt.shape[2]
    if isinstance(target, np.ndarray):
        target = target.astype(gt.dtype, copy=False)[:, None]
        if copies > _SHORT_GT:
            target = target[:, :, None]
    if copies > _SHORT_GT:
        return compare(gt, target).sum(axis=2, dtype=dtype)
    first = compare(gt[:, :, 0], target)
    if copies == 1:
        return first.astype(dtype)
    counts = np.add(first, compare(gt[:, :, 1], target), dtype=dtype)
    for i in range(2, copies):
        counts += compare(gt[:, :, i], target)
    return counts


def encoded_ploidy(gt: np.ndarray) -> np.ndarray:
    return _copy_counts(gt, None, np.intp)


def called_counts(
    gt: np.ndarray, alts: np.ndarray, allele: int | np.ndarray | None
) -> np.ndarray:
    """Return dosage or called ploidy, masking incomplete calls in place."""
    values = _copy_counts(gt, allele, np.float64)
    values[~complete_genotypes(gt, alts)] = np.nan
    return values


def complete_genotypes(gt: np.ndarray, alts: np.ndarray) -> np.ndarray:
    complete = gt[:, :, 0] >= 0
    copies = gt.shape[2]
    if copies > _SHORT_GT:
        complete &= ~(gt == _MISSING).any(axis=2)
    else:
        for i in range(1, copies):
            complete &= gt[:, :, i] != _MISSING

    # A gVCF placeholder preserves the raw ALT index but cannot establish
    # a particular allele. Compare one placeholder per row together, without
    # copying the whole GT. Handle additional ones and wide GTs row by row.
    rows = []
    codes = []
    for i, alt in enumerate(alts):
        if "<" in alt:
            for ix, token in enumerate(alt.split(","), 1):
                if is_non_ref_placeholder(token):
                    if copies > _SHORT_GT or (rows and rows[-1] == i):
                        complete[i] &= ~(gt[i] == ix).any(axis=1)
                    else:
                        rows.append(i)
                        codes.append(ix)
    if rows:
        selected = np.asarray(rows, dtype=np.intp)
        unresolved = np.asarray(codes, dtype=gt.dtype)[:, None]
        valid = complete[selected]
        for i in range(copies):
            valid &= gt[selected, :, i] != unresolved
        complete[selected] = valid
    return complete


def _diploid(raw: list[str], width: int) -> np.ndarray | None:
    """Decode fixed-width, GT-only diploids together. Validate all four bytes."""
    buf = ("\t".join(raw) + "\t").encode("ascii")
    cells = np.frombuffer(buf, dtype=np.uint8).reshape(len(raw), width, 4)
    if not (cells[:, :, 3] == 9).all():
        return None
    sep = cells[:, :, 1]
    if not ((sep == 47) | (sep == 124)).all():
        return None
    codes = cells[:, :, ::2]
    if not ((codes == 46) | ((codes >= 48) & (codes <= 57))).all():
        return None
    return cells


def _distinct_calls(formats, values, counts, width, rows, budget):
    """Parse each unique GT once per batch, checking allele bounds per site."""
    # Zero is reserved for absent GT. Dot alleles have their own entry and
    # contribute to encoded ploidy. Keep no genotype data between batches.
    lookup: dict[str, int] = {}
    indices = np.zeros((len(rows), width), dtype=np.intp)
    for slot, i in enumerate(rows):
        tokens = genotype_tokens(formats[i], values[i])
        if tokens is not None:
            indices[slot] = [lookup.setdefault(t, len(lookup) + 1) for t in tokens]

    calls = []
    copies = 1
    for token in lookup:
        if not _GT.fullmatch(token):
            raise ValueError("Invalid VCF GT.")
        call = _COPY.findall(token)
        calls.append(call)
        copies = max(copies, len(call))

    # Check before padding even the distinct GT table. A single wide call
    # widens every row, including diploids decoded on the fast path.
    if budget is not None:
        budget.include(copies=copies)
    shape = (len(calls) + 1, copies)
    gt = np.full(shape, _PAD, dtype=np.int32)
    phase = np.full(shape, _PAD, dtype=np.int8)
    limit = int(counts.max())
    for j, call in enumerate(calls, 1):
        for k, (prefix, value) in enumerate(call):
            ix = _MISSING if value == "." else int(value)
            # Reject an arbitrarily large integer before storing in int32.
            if ix >= limit:
                raise ValueError("GT allele index exceeds the VCF allele list.")
            gt[j, k] = ix
            phase[j, k] = _PHASE[prefix]
    if (gt.max(axis=1)[indices] >= counts[rows, None]).any():
        raise ValueError("GT allele index exceeds the VCF allele list.")
    return gt[indices], phase[indices]


def _decode(
    formats: tuple[str, ...],
    values: tuple[str, ...],
    counts: np.ndarray,
    width: int,
    budget: PaddedCallLimit | None,
):
    if _genotypes is not None:
        try:
            layouts = {fmt: format_keys(fmt) for fmt in dict.fromkeys(formats)}
        except ValueError:
            # Let the portable path identify the first error using its
            # usual row and allele validation order.
            layouts = {}
        if layouts and all(keys[0] == "GT" for keys in layouts.values()):
            decoded = _genotypes(
                values,
                tuple(len(layouts[f]) for f in formats),
                tuple(counts.tolist()),
                width,
            )
            if decoded is not None:
                gt, phase = decoded
                shape = (len(values), width, 2)
                return (
                    np.frombuffer(gt, dtype=np.int32).reshape(shape),
                    np.frombuffer(phase, dtype=np.int8).reshape(shape),
                )

    fast = [
        i
        for i, (fmt, raw) in enumerate(zip(formats, values, strict=True))
        if fmt == "GT" and len(raw) == width * 4 - 1 and raw.isascii()
    ]
    cells = _diploid([values[i] for i in fast], width) if fast else None
    if cells is None:
        return _distinct_calls(
            formats, values, counts, width, list(range(len(values))), budget
        )
    codes = cells[:, :, ::2].astype(np.int32)
    codes -= 48
    codes[codes == -2] = _MISSING
    if (codes >= counts[fast, None, None]).any():
        raise ValueError("GT allele index exceeds the VCF allele list.")
    separators = np.empty(codes.shape, dtype=np.int8)
    separators[:, :, 0] = -1
    separators[:, :, 1] = cells[:, :, 1] == 124
    if len(fast) == len(values):
        return codes, separators

    other = sorted(set(range(len(values))).difference(fast))
    alleles, indicators = _distinct_calls(formats, values, counts, width, other, budget)
    n = alleles.shape[2]
    shape = (len(values), width, max(2, n))
    gt = np.full(shape, _PAD, dtype=np.int32)
    phase = np.full(shape, _PAD, dtype=np.int8)
    gt[fast, :, :2] = codes
    phase[fast, :, :2] = separators
    gt[other, :, :n] = alleles
    phase[other, :, :n] = indicators
    return gt, phase


def site_columns(rows: list[list[str]], samples: tuple[str, ...]):
    chrom, pos, ids, ref, alt, qual, filters, info, fmt, values = zip(*rows, strict=True)
    fields = (
        chrom[0], samples, np.asarray(pos, dtype=np.int64),
        *(np.asarray(items, dtype=object) for items in (ids, ref, alt, qual, filters, info, fmt)),
    )
    return fields, fmt, values, np.array([allele_cardinality(a) for a in alt])


def genotype_batch(
    rows: list[list[str]],
    samples: tuple[str, ...],
    budget: PaddedCallLimit | None = None,
) -> GenotypeBatch:
    """Rows contain nine site columns followed by the selected sample text."""
    if budget is not None:
        budget.include(calls=len(rows) * len(samples))
    fields, fmt, values, counts = site_columns(rows, samples)
    gt, phase = _decode(fmt, values, counts, len(samples), budget)
    return GenotypeBatch(*fields, gt, phase, values, counts)
