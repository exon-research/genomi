"""One JSON document per review. New exports place each complete term on a line."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from typing import Any, BinaryIO

END = "]}}\n"
Record = dict[str, Any]


def _invalid(value: str) -> None:
    raise ValueError("Non-finite number in score review.")


def _finite(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _invalid(value)
    return number


def header(metadata: Record, selected: Record) -> str:
    """Start the actual nested score_terms.rows array, leaving it open."""
    full = {**metadata, "score_terms": {**selected, "rows": []}}
    text = json.dumps(full, allow_nan=False, separators=(",", ":"))
    return text.removesuffix("]}}") + "\n"


def _terms(data: Record) -> list[Record]:
    try:
        terms = data["score_terms"]
        total = terms["total"]
        rows = terms.pop("rows")
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Malformed score review.") from error
    if type(total) is not int or total < 0 or not isinstance(rows, list):
        raise ValueError("Expected a score term array and count.")
    return rows


def _records(stream: BinaryIO) -> Iterator[Record]:
    decode = json.JSONDecoder(parse_constant=_invalid, parse_float=_finite).decode
    first = True
    more = False
    trailer = END.encode()
    for line in stream:
        if line == trailer:
            if more or stream.read(1):
                raise ValueError("Unexpected trailing data in the score review.")
            return
        if not first and not more:
            raise ValueError("Missing score term separator.")
        first = False
        more = line.endswith(b",\n")
        row = decode((line[:-2] if more else line).decode("utf-8"))
        if not isinstance(row, dict):
            raise ValueError("Expected a score term object.")
        yield row
    raise ValueError("Incomplete score review.")


def inspect(stream: BinaryIO) -> tuple[Record, bool]:
    """Validate every row before exposing the table. Keep only the metadata."""
    first = stream.readline()
    if first.endswith(b'"rows":[\n'):
        try:
            data = json.loads(first + END.encode(), parse_constant=_invalid, parse_float=_finite)
            _terms(data)
            selection = data.pop("score_terms")
            # Check the complete nesting. A different field may also be named rows.
            if first == header(data, selection).encode():
                if sum(1 for _ in _records(stream)) == selection["total"]:
                    data["score_terms"] = selection
                    return data, True
        except ValueError:
            # A different host may use arbitrary whitespace or wrap its rows.
            pass

    stream.seek(0)
    data = json.load(stream, parse_constant=_invalid, parse_float=_finite)
    rows = _terms(data)
    if len(rows) != data["score_terms"]["total"] or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Invalid or incomplete score terms.")
    return data, False


def read(stream: BinaryIO, framed: bool) -> Iterator[Record]:
    """Use the layout verified at open. Return independent dictionaries on every pass."""
    if framed:
        stream.readline()
        yield from _records(stream)
    else:
        yield from _terms(json.load(stream, parse_constant=_invalid, parse_float=_finite))
