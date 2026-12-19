"""A SQLite database that is only ever encrypted on disk.

The file holds one sealed SQLite image: table names, rows, indexes and
timestamps are all inside the ciphertext. Opening it decrypts the image into
memory. Closing it after a change seals the whole image again under a fresh
nonce and replaces the file in one step, so a reader sees the old file or the
new one and never a part of either. The key is kept apart from the file. A
file that was altered, or whose key this machine does not hold, is refused and
left as it is.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .private_storage import PRIVATE_FILE_MODE, refuse_symlink
from .store_keys import create_key, find_key, forget_key

try:  # POSIX only.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

_MAGIC = b"GENOMI-SEALED-SQLITE\x00\x01"
_KEY_ID_CHARACTERS = 32
_NONCE_BYTES = 12
_HEADER_BYTES = len(_MAGIC) + _KEY_ID_CHARACTERS
_PLAIN_SQLITE = b"SQLite format 3\x00"
_LOCK_POLL_SECONDS = 0.05

_GUARD = threading.Lock()
_THREAD_LOCKS: dict[Path, threading.RLock] = {}
_LOCK_DESCRIPTORS: set[int] = set()
_OPEN = threading.local()


class SealedStoreError(Exception):
    """A sealed store that cannot be opened, with a code the caller reports."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@contextlib.contextmanager
def open_sealed_sqlite(path: str | Path, *, lock_timeout_seconds: float) -> Iterator[sqlite3.Connection]:
    """Use the database in memory; on leaving without an error, seal what changed back to the file.

    One opening at a time holds the file, across threads and processes. Opening it
    again inside that opening continues the same work.
    """
    target = _one_name(path)
    with _GUARD:
        thread_lock = _THREAD_LOCKS.setdefault(target, threading.RLock())
    with thread_lock:
        held: dict[Path, sqlite3.Connection] = _OPEN.__dict__.setdefault("connections", {})
        unkept: set[Path] = _OPEN.__dict__.setdefault("unkept", set())
        if target in held:
            connection = held[target]
            connection.execute("savepoint inner_opening")
            try:
                yield connection
            except BaseException:
                # Work that failed inside an opening is not kept, whatever the opening goes on to do.
                try:
                    connection.execute("rollback to inner_opening")
                    connection.execute("release inner_opening")
                except sqlite3.Error:
                    unkept.add(target)
                raise
            with contextlib.suppress(sqlite3.Error):
                connection.execute("release inner_opening")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        refuse_symlink(target)
        with _file_lock(target, lock_timeout_seconds):
            image, key_id, key = _load(target)
            connection = sqlite3.connect(":memory:")
            try:
                connection.row_factory = sqlite3.Row
                if image:
                    connection.deserialize(image)
                connection.execute("pragma foreign_keys = on")
                held[target] = connection
                yield connection
                if target in unkept:
                    raise SealedStoreError("sealed_store_busy", "Work inside this opening failed, so none of it was kept.")
                connection.commit()
                current = connection.serialize()
                if current != image and (image or connection.execute("select 1 from sqlite_master").fetchone()):
                    _seal(target, current, key_id, key)
            finally:
                held.pop(target, None)
                unkept.discard(target)
                connection.close()


def seal_plain_sqlite(path: str | Path, *, lock_timeout_seconds: float) -> bool:
    """Seal a database written before stores were sealed. Opening never does this: only the update step may."""
    target = _one_name(path)
    if not target.is_file():
        return False
    with _GUARD:
        thread_lock = _THREAD_LOCKS.setdefault(target, threading.RLock())
    with thread_lock:
        refuse_symlink(target)
        with _file_lock(target, lock_timeout_seconds):
            try:
                with open(target, "rb") as handle:
                    plain = handle.read(len(_PLAIN_SQLITE)) == _PLAIN_SQLITE
            except FileNotFoundError:
                return False
            if not plain:
                return False
            # Anything still in the write-ahead log is folded into the image first.
            with contextlib.closing(sqlite3.connect(target)) as earlier:
                earlier.execute("pragma journal_mode = delete")
                image = earlier.serialize()
            _seal(target, image, None, None)
            return True


def sealed_key_storage(path: str | Path) -> str | None:
    """Where the key of the sealed file at this path is kept, when this machine holds it."""
    key_id = _key_id(Path(path))
    found = find_key(key_id) if key_id else None
    return found[1] if found else None


def is_sealed(path: str | Path) -> bool:
    """Whether the file at this path is a sealed store."""
    return _key_id(Path(path)) is not None


def sealed_store_key_ids(directory: str | Path) -> dict[Path, str]:
    """The sealed files directly inside a directory, each with the id of its key."""
    key_ids = {}
    with contextlib.suppress(OSError):
        for entry in Path(directory).iterdir():
            key_id = _key_id(entry) if entry.is_file() and not entry.is_symlink() else None
            if key_id:
                key_ids[entry] = key_id
    return key_ids


def forget_sealed_store_keys(key_ids: list[str]) -> None:
    """Remove the keys of sealed stores that are gone."""
    for key_id in key_ids:
        forget_key(key_id)


def _one_name(path: str | Path) -> Path:
    """One path for one file, however its directory was reached."""
    given = Path(os.path.abspath(path))
    return Path(os.path.realpath(given.parent)) / given.name


def _key_id(path: Path) -> str | None:
    try:
        with open(path, "rb") as handle:
            header = handle.read(_HEADER_BYTES)
    except OSError:
        return None
    if len(header) != _HEADER_BYTES or not header.startswith(_MAGIC):
        return None
    key_id = header[len(_MAGIC):].decode("ascii", "replace")
    return key_id if all(character in "0123456789abcdef" for character in key_id) else None


def _load(target: Path) -> tuple[bytes | None, str | None, bytes | None]:
    """The decrypted image with its key, or nothing for a store not written yet."""
    try:
        with open(target, "rb") as handle:
            sealed = handle.read()
    except FileNotFoundError:
        return None, None, None
    if not sealed:
        return None, None, None
    key_id = _key_id(target)
    if key_id is None or len(sealed) < _HEADER_BYTES + _NONCE_BYTES + 16:
        raise SealedStoreError("sealed_store_unreadable", "This file is not a sealed Genomi store.")
    found = find_key(key_id)
    if found is None:
        raise SealedStoreError(
            "sealed_store_key_unavailable",
            "This computer does not hold the key of this sealed store. It opens where it was written, "
            "or after it is carried here with its genome.",
        )
    nonce, body = sealed[_HEADER_BYTES:_HEADER_BYTES + _NONCE_BYTES], sealed[_HEADER_BYTES + _NONCE_BYTES:]
    try:
        image = AESGCM(found[0]).decrypt(nonce, body, sealed[:_HEADER_BYTES])
    except InvalidTag as exc:
        raise SealedStoreError("sealed_store_unreadable", "This sealed store was altered or belongs to another key.") from exc
    if not image.startswith(_PLAIN_SQLITE):
        raise SealedStoreError("sealed_store_unreadable", "This sealed store does not hold a database.")
    return image, key_id, found[0]


def _seal(target: Path, image: bytes, key_id: str | None, key: bytes | None) -> None:
    if key is None or key_id is None:
        key_id, key, _ = create_key()
    header = _MAGIC + key_id.encode("ascii")
    nonce = os.urandom(_NONCE_BYTES)
    descriptor, pending = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:  # mkstemp opens the file for its owner alone
            handle.write(header + nonce + AESGCM(key).encrypt(nonce, image, header))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(pending, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(pending)
        raise
    for suffix in ("-wal", "-shm", "-journal"):
        with contextlib.suppress(OSError):
            os.unlink(f"{target}{suffix}")
    with contextlib.suppress(OSError):
        directory = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


@contextlib.contextmanager
def _file_lock(target: Path, timeout_seconds: float) -> Iterator[None]:
    """Hold the store against other processes for one read, change and seal."""
    if fcntl is None:
        yield
        return
    lock_path = target.with_name(f".{target.name}.lock")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(lock_path, flags, PRIVATE_FILE_MODE)
    _LOCK_DESCRIPTORS.add(descriptor)
    try:
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise SealedStoreError("sealed_store_busy", "Another Genomi process is using this store.") from None
                time.sleep(_LOCK_POLL_SECONDS)
        yield
    finally:
        # Unlock by name: closing alone leaves the lock held while a forked child still has the descriptor.
        _LOCK_DESCRIPTORS.discard(descriptor)
        with contextlib.suppress(OSError):
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _forget_inherited_state() -> None:
    for descriptor in tuple(_LOCK_DESCRIPTORS):
        with contextlib.suppress(OSError):
            os.close(descriptor)
    _LOCK_DESCRIPTORS.clear()
    _THREAD_LOCKS.clear()
    _OPEN.__dict__.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_inherited_state)
