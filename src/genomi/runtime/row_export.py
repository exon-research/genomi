"""Bounded-memory, private row exports. File names never enter receipts."""

from __future__ import annotations

import hashlib
import json
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from .private_storage import new_private_export


class RowExportError(ValueError):
    """The destination cannot be published as a new private file."""


class RowWriter:
    def __init__(self, stream: BinaryIO):
        self._stream = stream
        self._digest = hashlib.sha256()
        self._encode = json.JSONEncoder(allow_nan=False, separators=(",", ":"), ensure_ascii=False).encode
        self.count = 0

    def write(self, row: dict[str, Any]) -> None:
        data = (self._encode(row) + "\n").encode()
        self._stream.write(data)
        self._digest.update(data)
        self.count += 1

    def receipt(self) -> dict[str, Any]:
        return {
            "sha256": self._digest.hexdigest(),
            "size_bytes": self._stream.tell(),
            "row_count": self.count,
        }


@contextmanager
def row_export(target: Path, publication: AbstractContextManager[None]) -> Iterator[RowWriter]:
    """Newline-delimited JSON objects, in the evidence producer's order."""
    try:
        with new_private_export(target, publication) as stream:
            yield RowWriter(stream)
    except FileExistsError as exc:
        raise RowExportError("Choose a new path for the row export.") from exc
    except OSError as exc:
        raise RowExportError("Could not complete the local row export.") from exc
