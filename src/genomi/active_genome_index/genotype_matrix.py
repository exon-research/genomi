"""Decode one batch of selected VCF columns to sample-aligned NumPy arrays."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

from .numeric_format import NumericField, numeric_projection
from .observations import is_non_ref_placeholder
from .sample_fields import allele_cardinality, format_keys, genotype_tokens

_MISSING = -1
_PAD = -2
_GT = re.compile(r"[/|]?(?:[0-9]+|\.)(?:[/|](?:[0-9]+|\.))*")
_COPY = re.compile(r"([/|]?)([0-9]+|\.)")
_PHASE = {"": -1, "/": 0, "|": 1}


@dataclass(frozen=True, eq=False)
class GenotypeBatch:
    """Records by samples, in original row order and requested sample order.

    gt[row, sample, copy] holds the VCF allele index (0 = REF), -1 for an
    explicit missing allele or -2 for padding. No GT means all padding.
    phase uses the same shape with 1 for |, 0 for /, -1 where the first
    indicator was omitted and -2 for padding. Keep PS, PSL and other phase
    metadata when interpreting order across records. FORMAT and INFO
    strings are as supplied, including any original cohort statistics.
    """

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
    gt: np.ndarray
    phase: np.ndarray
    _values: tuple[str, ...] = field(repr=False)
    _allele_count: np.ndarray = field(repr=False)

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
        if self.gt.shape[2] == 2:
            values = np.add(
                self.gt[:, :, 0] == int(allele),
                self.gt[:, :, 1] == int(allele),
                dtype=np.float64,
            )
        else:
            values = (self.gt == int(allele)).sum(axis=2, dtype=np.float64)
        values[~self.called] = np.nan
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
        return numeric_projection(names, max_bytes, self.gt.shape[:2], self.fields)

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


def encoded_ploidy(gt: np.ndarray) -> np.ndarray:
    if gt.shape[2] == 2:
        return np.add(gt[:, :, 0] != _PAD, gt[:, :, 1] != _PAD, dtype=np.intp)
    return (gt != _PAD).sum(axis=2)


def complete_genotypes(gt: np.ndarray, alts: np.ndarray) -> np.ndarray:
    complete = gt[:, :, 0] >= 0
    if gt.shape[2] == 2:
        complete &= gt[:, :, 1] != _MISSING
    else:
        complete &= ~(gt == _MISSING).any(axis=2)
    # A gVCF placeholder preserves the raw ALT index but cannot establish
    # a particular allele. Match the single-sample observation policy.
    for i, alt in enumerate(alts):
        if "<" in alt:
            for ix, token in enumerate(alt.split(","), 1):
                if is_non_ref_placeholder(token):
                    complete[i] &= ~(gt[i] == ix).any(axis=1)
    return complete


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


def _distinct_calls(formats, values, counts, width, rows):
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
    formats: tuple[str, ...], values: tuple[str, ...], counts: np.ndarray, width: int
):
    fast = [
        i
        for i, (fmt, raw) in enumerate(zip(formats, values, strict=True))
        if fmt == "GT" and len(raw) == width * 4 - 1 and raw.isascii()
    ]
    cells = _diploid([values[i] for i in fast], width) if fast else None
    if cells is None:
        return _distinct_calls(formats, values, counts, width, list(range(len(values))))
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
    alleles, indicators = _distinct_calls(formats, values, counts, width, other)
    n = alleles.shape[2]
    shape = (len(values), width, max(2, n))
    gt = np.full(shape, _PAD, dtype=np.int32)
    phase = np.full(shape, _PAD, dtype=np.int8)
    gt[fast, :, :2] = codes
    phase[fast, :, :2] = separators
    gt[other, :, :n] = alleles
    phase[other, :, :n] = indicators
    return gt, phase


def genotype_batch(rows: list[list[str]], samples: tuple[str, ...]) -> GenotypeBatch:
    """Rows contain nine site columns followed by the selected sample text."""
    chrom, pos, ids, ref, alt, qual, filters, info, fmt, values = zip(
        *rows, strict=True
    )
    counts = np.array([allele_cardinality(a) for a in alt])
    gt, phase = _decode(fmt, values, counts, len(samples))
    return GenotypeBatch(
        chrom[0],
        samples,
        np.asarray(pos, dtype=np.int64),
        *(
            np.asarray(items, dtype=object)
            for items in (ids, ref, alt, qual, filters, info, fmt)
        ),
        gt,
        phase,
        values,
        counts,
    )
