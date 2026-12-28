"""The term review stays a single JSON document, with one complete term per line."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, BinaryIO

ROWS = '"rows":[\n'
END = "]}}\n"
Record = dict[str, Any]


def _records(stream: BinaryIO) -> Iterator[Record]:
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
        yield json.loads(line[:-2] if more else line)
    raise ValueError("Incomplete score review.")


def _parts(stream: BinaryIO) -> tuple[Record, Iterator[Record]]:
    header = stream.readline()
    if header.endswith(ROWS.encode()):
        # The writer closes the two outer objects immediately after the array.
        metadata = json.loads(header + END.encode())
        rows = metadata["score_terms"].pop("rows")
        if rows != []:
            raise ValueError("Unexpected score term header.")
        return metadata, _records(stream)

    # Hosts predating the line boundaries can still publish a compact document.
    metadata = json.loads(header + stream.read())
    rows = metadata["score_terms"].pop("rows")
    if not isinstance(rows, list):
        raise ValueError("Expected a score term array.")
    return metadata, iter(rows)

def read(stream: BinaryIO) -> tuple[Record, Iterator[Record]]:
    """Separate metadata from a fresh, single-pass iterator on an open verified file."""
    try:
        metadata, rows = _parts(stream)
        total = metadata["score_terms"]["total"]
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Malformed score review.") from error
    if type(total) is not int or total < 0:
        raise ValueError("Invalid score term count.")

    def checked() -> Iterator[Record]:
        count = 0
        for row in rows:
            count += 1
            if count > total or not isinstance(row, dict):
                raise ValueError("Unexpected score term.")
            yield row
        if count != total:
            raise ValueError("Incomplete score terms.")

    return metadata, checked()
