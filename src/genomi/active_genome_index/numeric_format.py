"""Explicit numeric projections of raw VCF sample fields, with their source lengths."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from numbers import Integral

import numpy as np

from .sample_fields import format_keys

_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


@dataclass(frozen=True, eq=False)
class NumericField:
    """Sample values in the original comma order, without inferred allele labels.

    values[record, sample, component] is float64. Explicit dots and tail
    padding are NaN. lengths[record, sample] counts the components actually
    written including dots. Zero means the key or trailing value was omitted.
    """

    values: np.ndarray
    lengths: np.ndarray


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


def _value(token: str, name: str) -> float:
    if token == ".":
        return math.nan
    if not _NUMBER.fullmatch(token):
        raise ValueError(f"Expected finite numeric FORMAT/{name} values or dots.")
    value = float(token)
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


def numeric_projection(
    names: Sequence[str],
    max_bytes: int,
    shape: tuple[int, int],
    fields: Callable[..., dict[str, np.ndarray]],
) -> dict[str, NumericField]:
    if (
        not isinstance(max_bytes, Integral)
        or isinstance(max_bytes, bool)
        or max_bytes < 1
    ):
        raise ValueError("max_bytes must be a positive integer.")
    keys = numeric_keys(names)
    # Even one component needs a float64 and a uint32 length per cell.
    # Check the lower bound before allocating a raw table for every key.
    if numeric_size(len(keys) * shape[0] * shape[1]) > int(max_bytes):
        raise ValueError("Numeric FORMAT arrays exceed max_bytes.")
    raw = fields(*keys)
    widths = {k: column_width(v) for k, v in raw.items()}
    if sum(numeric_size(v.size, widths[k]) for k, v in raw.items()) > int(max_bytes):
        raise ValueError(
            "Numeric FORMAT arrays exceed max_bytes. Reduce batch_size or request fewer fields."
        )
    return {
        key: decode_numeric(key, values, widths[key]) for key, values in raw.items()
    }
