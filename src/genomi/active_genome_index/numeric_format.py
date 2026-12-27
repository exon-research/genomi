"""Explicit numeric projections of raw VCF sample fields, with their source lengths."""

from __future__ import annotations

import math
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from numbers import Integral

import numpy as np

from .format_projection import format_projection, format_rows
from .sample_fields import format_keys

try:
    from . import _panel_fields
except ImportError:
    _panel_fields = None

_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_MIN_VCF_INTEGER = -(2**31) + 8  # The first eight int32 values are reserved.


@dataclass(frozen=True, eq=False)
class NumericField:
    """Sample values in the original comma order, without inferred allele labels.

    values[record, sample, component] is float64. Explicit dots and tail
    padding are NaN. lengths[record, sample] counts the components actually
    written including dots. Zero means the key or trailing value was omitted.
    """

    values: np.ndarray
    lengths: np.ndarray


@dataclass(frozen=True, eq=False)
class AlleleField:
    """Float64 ALT and optional REF values indexed by aligned allele and sample."""

    alt: np.ndarray
    ref: np.ndarray | None


def numeric_keys(names: Sequence[str]) -> tuple[str, ...]:
    if isinstance(names, str) or not isinstance(names, Sequence) or not names:
        raise ValueError("Supply at least one numeric FORMAT key.")
    keys = tuple(names)
    for key in keys:
        if not isinstance(key, str) or key in ("", ".", "GT") or ":" in key:
            raise ValueError("Supply one numeric FORMAT key other than GT per field.")
        format_keys(key)
    if len(set(keys)) != len(keys):
        raise ValueError("Supply distinct numeric FORMAT keys.")
    return keys


def numeric_size(cells: int, width: int = 1) -> int:
    """Storage for a float64 list and its uint32 length at every cell."""
    return cells * (8 * width + 4)


def column_width(raw: np.ndarray) -> int:
    return max((v.count(",") + 1 for v in raw.flat if v is not None), default=1)


def _value(token: str, name: str, integer: bool = False) -> float:
    if token == ".":
        return math.nan
    if not _NUMBER.fullmatch(token):
        raise ValueError(f"Expected finite numeric FORMAT/{name} values or dots.")
    value = float(token)
    if integer and (
        not token.lstrip("+-").isdigit() or not _MIN_VCF_INTEGER <= value < 2**31
    ):
        raise ValueError(f"Expected a VCF Integer for FORMAT/{name}.")
    if not math.isfinite(value) or (
        value == 0 and re.search("[1-9]", token.lower().partition("e")[0])
    ):
        raise ValueError(f"FORMAT/{name} value outside float64 range.")
    if abs(value) >= 2**53 and token.lstrip("+-").isdigit():
        digits = token.lstrip("+-0")
        if len(digits) > 309 or int(digits) != abs(value):
            raise ValueError(f"FORMAT/{name} integer would lose precision.")
    return value


def _decode(name: str, texts, rows: np.ndarray, lengths: np.ndarray) -> None:
    for i, text in enumerate(texts):
        if text is not None:
            parts = text.split(",")
            if len(parts) > rows.shape[1]:
                raise ValueError("Panel FORMAT width changed between passes.")
            lengths[i] = len(parts)
            for j, token in enumerate(parts):
                rows[i, j] = _value(token, name)


def decode_numeric(name: str, raw: np.ndarray, width: int) -> NumericField:
    """Validate each distinct cell once per chunk when values recur often."""
    values = np.full((*raw.shape, width), np.nan, dtype="<f8")
    lengths = np.zeros(raw.shape, dtype="<u4")
    rows = values.reshape(raw.size, width)
    flat = lengths.ravel()
    texts = raw.ravel()
    # Bound scratch for wide lists. Keys and converted values stay local
    # to this call and this source, including dots and omitted components.
    step = max(1, min(16384, (1 << 20) // numeric_size(1, width)))
    for offset in range(0, raw.size, step):
        section = slice(offset, offset + step)
        cells = texts[section]
        if len(cells) >= 64:
            keys = dict.fromkeys(cells)
            if len(keys) * 2 < len(cells):
                codes = {key: i for i, key in enumerate(keys)}
                idx = np.fromiter(
                    map(codes.__getitem__, cells), dtype=np.intp, count=len(cells)
                )
                table = np.full((len(keys), width), np.nan, dtype="<f8")
                sizes = np.zeros(len(keys), dtype="<u4")
                _decode(name, keys, table, sizes)
                rows[section] = table[idx]
                flat[section] = sizes[idx]
                continue
        _decode(name, cells, rows[section], flat[section])
    return NumericField(values, lengths)


def _packed(batch, keys, shape, rows, take, limit):
    """Avoid building intermediate object arrays for ordinary numeric fields."""
    if (
        _panel_fields is None
        or batch is None
        or not shape[1]
        or len(keys) > 255
        or sys.byteorder != "little"
    ):
        return None
    # Zero skips a source key. A missing key or short sample leaves its
    # length at zero. Keep the plan local to this projection.
    targets = {key: i for i, key in enumerate(keys, 1)}
    layouts = {
        fmt: bytes(targets.get(k, 0) for k in format_keys(fmt))
        for fmt in dict.fromkeys(batch.formats)
    }
    order = tuple(range(shape[0])) if rows is None else tuple(rows.tolist())
    if take is None:
        columns = tuple(range(shape[1]))
    else:
        # Shared sample lists may differ in both size and order. For unusual
        # selectors keep the exact indexing semantics of the text reader.
        if not len(take) or len(take) * 8 < len(batch.samples):
            return None
        reverse = [-1] * len(batch.samples)
        for j, k in enumerate(take.tolist()):
            if not 0 <= k < len(reverse) or reverse[k] != -1:
                return None
            reverse[k] = j
        columns = tuple(reverse)
    packed = _panel_fields.pack(
        batch._values,
        tuple(map(layouts.__getitem__, batch.formats)),
        order,
        columns,
        *shape,
        len(keys),
        min(limit, sys.maxsize),
    )
    if packed is None:
        return None
    return {
        key: NumericField(
            np.frombuffer(packed[2 * i], dtype="<f8").reshape(*shape, -1),
            np.frombuffer(packed[2 * i + 1], dtype="<u4").reshape(shape),
        )
        for i, key in enumerate(keys)
    }


def _check_budget(max_bytes: int, required: int) -> None:
    if (
        not isinstance(max_bytes, Integral)
        or isinstance(max_bytes, bool)
        or max_bytes < 1
    ):
        raise ValueError("max_bytes must be a positive integer.")
    if required > int(max_bytes):
        raise ValueError("Numeric FORMAT arrays exceed max_bytes.")


def numeric_projection(
    names: Sequence[str],
    max_bytes: int,
    shape: tuple[int, int],
    batch,
    rows: np.ndarray | None = None,
    take: np.ndarray | None = None,
) -> dict[str, NumericField]:
    keys = numeric_keys(names)
    # Even one component needs a float64 and a uint32 length per cell.
    # Check the lower bound before allocating a raw table for every key.
    _check_budget(max_bytes, numeric_size(len(keys) * shape[0] * shape[1]))
    packed = _packed(batch, keys, shape, rows, take, int(max_bytes))
    if packed is not None:
        return packed
    raw = format_projection(batch, keys, shape, rows, take)
    widths = {k: column_width(v) for k, v in raw.items()}
    if sum(numeric_size(v.size, widths[k]) for k, v in raw.items()) > int(max_bytes):
        raise ValueError(
            "Numeric FORMAT arrays exceed max_bytes. Reduce batch_size or request fewer fields."
        )
    return {
        key: decode_numeric(key, values, widths[key]) for key, values in raw.items()
    }


def allele_projection(
    name: str,
    declaration: tuple[str, str],
    max_bytes: int,
    shape: tuple[int, int],
    batch,
    rows: np.ndarray,
    alt_index: np.ndarray,
    take: np.ndarray | None,
) -> AlleleField:
    """Validate whole source vectors without allocating a padded component axis."""
    number, kind = declaration
    if number not in ("A", "R") or kind not in ("Integer", "Float"):
        raise ValueError(
            f"FORMAT/{name} requires Number=A or R and Type=Integer or Float."
        )
    include_ref = number == "R"
    integer = kind == "Integer"
    _check_budget(max_bytes, 8 * shape[0] * shape[1] * (1 + include_ref))
    alt = np.full(shape, np.nan)
    ref = np.full(shape, np.nan) if include_ref else None
    if batch is None or not shape[1]:
        return AlleleField(alt, ref)

    # Number=A omits component zero. Keep all sibling ALTs, including symbolic
    # ones, when validating source cardinality and selecting the target.
    offset = 0 if include_ref else 1
    for i, columns, samples in format_rows(batch, (name,), take):
        column = columns[0][0]
        width = batch._allele_count[i] - offset
        target = alt_index[i] - offset
        row = rows[i]
        for j, cells in enumerate(samples):
            if column >= len(cells) or cells[column] == ".":
                continue
            text = cells[column]
            if text.count(",") + 1 != width:
                raise ValueError(
                    f"Expected {width} components for FORMAT/{name} (Number={number})."
                )
            for k, token in enumerate(text.split(",")):
                value = _value(token, name, integer)
                if k == target:
                    alt[row, j] = value
                elif k == 0 and ref is not None:
                    ref[row, j] = value
    return AlleleField(alt, ref)
