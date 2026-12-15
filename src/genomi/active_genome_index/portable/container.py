"""A streamable AGI backup. Paths and extraction instructions have no encoding.

MAGIC, UInt64 index length, SQLite bytes, zero or more (32-byte digest,
UInt64 length, object bytes), SHA-256 of all preceding bytes. Integers are
big-endian. A separate, caller-pinned SHA-256 covers the complete file.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import BinaryIO, Iterable, Iterator

from ...runtime.private_storage import _fsync_directory

_MAGIC = b"Genomi AGI\x00\x01"
_BUFFER = 1024 * 1024
_HASH_BYTES = 32


class BackupError(ValueError):
    """A safe reason code, never a filesystem path or a database message."""


def require(condition, reason: str = "invalid_backup") -> None:
    if not condition:
        raise BackupError(reason)


def digest(value: object) -> str:
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "invalid_sha256")
    return value


@dataclass(frozen=True)
class Contents:
    sha256: str
    size_bytes: int
    agi_artifact_sha256: str
    objects: set[str]


@contextmanager
def _regular_file(path: Path) -> Iterator[BinaryIO]:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "local_file_required")
        yield handle


def _transfer(src: BinaryIO, dest: BinaryIO, size: int, checksum) -> str:
    payload = hashlib.sha256()
    while size:
        block = src.read(min(size, _BUFFER))
        require(block, "truncated_backup")
        checksum.update(block)
        payload.update(block)
        dest.write(block)
        size -= len(block)
    return payload.hexdigest()


def _object_key(sha256: str) -> str:
    return f"{sha256[:2]}/{sha256}"


def write_backup(destination: Path, agi_path: Path,
                 objects: Iterable[tuple[str, Path]]) -> Contents:
    """Publish only a complete, private file. A concurrent creator always wins."""
    require(destination.suffix == ".agi", "agi_file_required")
    require(not os.path.lexists(destination), "destination_exists")
    keys = set()
    checksum = hashlib.sha256()
    with tempfile.NamedTemporaryFile(dir=destination.parent) as out:
        def append(prefix: bytes, path: Path) -> str:
            with _regular_file(path) as raw:
                length = os.fstat(raw.fileno()).st_size
                header = prefix + length.to_bytes(8, "big")
                checksum.update(header)
                out.write(header)
                result = _transfer(raw, out, length, checksum)
                require(not raw.read(1), "backup_input_changed")
                return result

        artifact = append(_MAGIC, agi_path)
        for key, path in objects:
            sha256 = digest(key[3:])
            require(key == _object_key(sha256) and key not in keys)
            require(append(bytes.fromhex(sha256), path) == sha256, "archive_integrity_failed")
            keys.add(key)
        trailer = checksum.digest()
        out.write(trailer)
        checksum.update(trailer)
        out.flush()
        os.fsync(out.fileno())
        result = Contents(checksum.hexdigest(), out.tell(), artifact, keys)
        try:
            os.link(out.name, destination)
            _fsync_directory(destination.parent)
        except FileExistsError as exc:
            raise BackupError("destination_exists") from exc
    return result


def read_backup(backup: Path, expected: str | None, agi_path: Path, objects: Path) -> Contents:
    """Stage in a new private directory. Verify the entire stream before parsing."""
    if expected is not None:
        digest(expected)
    checksum = hashlib.sha256()
    keys = set()
    with _regular_file(backup) as raw:
        size = os.fstat(raw.fileno()).st_size
        end = size - _HASH_BYTES

        def take(count: int) -> bytes:
            require(raw.tell() + count <= end, "truncated_backup")
            data = raw.read(count)
            require(len(data) == count, "truncated_backup")
            checksum.update(data)
            return data

        def extract(path: Path) -> str:
            length = int.from_bytes(take(8), "big")
            require(0 < length <= end - raw.tell(), "invalid_backup_size")
            with path.open("xb") as target:
                os.fchmod(target.fileno(), 0o600)
                result = _transfer(raw, target, length, checksum)
                target.flush()
                os.fsync(target.fileno())
                return result

        require(take(len(_MAGIC)) == _MAGIC, "unknown_backup_format")
        artifact = extract(agi_path)
        while raw.tell() < end:
            sha256 = take(_HASH_BYTES).hex()
            key = _object_key(sha256)
            require(key not in keys, "duplicate_archive_object")
            path = objects / key
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            require(extract(path) == sha256, "archive_integrity_failed")
            keys.add(key)
        trailer = raw.read(_HASH_BYTES)
        require(trailer == checksum.digest() and not raw.read(1), "backup_integrity_failed")
        checksum.update(trailer)
        actual = checksum.hexdigest()
        require(expected is None or actual == expected, "backup_sha256_mismatch")
        return Contents(actual, size, artifact, keys)
