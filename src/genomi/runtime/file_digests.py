"""Small, host-lifetime digest cache shared with that host's detached jobs.

Slots live in an anonymous file inherited explicitly by workers. No path,
permission, result, or genome record is stored. A collision only loses a hit.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import stat
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import BinaryIO

_BUCKETS = 1024
_WAYS = 4
_WIDTH = 64
_BUCKET_BYTES = _WAYS * _WIDTH
_STAMP_TICK_NANOSECONDS = 50_000_000
_lock = threading.Lock()
_host: BinaryIO | None = None
_current: ContextVar[int | None] = ContextVar("digest_cache_fd", default=None)


def reset_host() -> None:
    global _host
    with _lock:
        if _host is not None:
            _host.close()
        _host = None


atexit.register(reset_host)


@contextmanager
def host_scope():
    global _host
    if (active := descriptor()) is not None:
        yield active
        return
    fd = None
    if os.name == "posix":
        with _lock:
            try:
                if _host is None:
                    _host = tempfile.TemporaryFile(buffering=0)
                # Keep this call valid even if another transport reinitializes.
                fd = os.dup(_host.fileno())
            except OSError:
                pass
    try:
        with use_descriptor(fd):
            yield fd
    finally:
        if fd is not None:
            os.close(fd)


@contextmanager
def use_descriptor(fd: int | None):
    token = _current.set(fd)
    try:
        yield
    finally:
        _current.reset(token)


def descriptor() -> int | None:
    return _current.get()


def fingerprint(path: Path) -> tuple[int, ...]:
    info = path.stat(follow_symlinks=False)
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def key(path: Path, stamp: tuple[int, ...], scope: object) -> bytes | None:
    if descriptor() is None or not stat.S_ISREG(stamp[2]) or not stamp[1]:
        return None
    data = json.dumps((str(path.absolute()), stamp, scope), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).digest()


def _offset(token: bytes) -> int:
    return (int.from_bytes(token[:4], "big") % _BUCKETS) * _BUCKET_BYTES


def lookup(token: bytes | None) -> str | None:
    fd = descriptor()
    if fd is None or token is None:
        return None
    try:
        data = os.pread(fd, _BUCKET_BYTES, _offset(token))
    except OSError:
        return None
    for start in range(0, len(data) - _WIDTH + 1, _WIDTH):
        slot = data[start:start + _WIDTH]
        if slot[:32] == hashlib.sha256(token + slot[32:]).digest():
            return slot[32:].hex()
    return None


def remember(token: bytes | None, digest: str) -> None:
    fd = descriptor()
    if fd is None or token is None:
        return
    value = bytes.fromhex(digest)
    try:
        offset = _offset(token)
        data = os.pread(fd, _BUCKET_BYTES, offset)
        entry = hashlib.sha256(token + value).digest() + value
        # Colliding AGI, match and library digests should coexist. Concurrent
        # writers can replace one slot, whose tag is validated on every hit.
        for start in range(0, _BUCKET_BYTES, _WIDTH):
            slot = data[start:start + _WIDTH]
            if slot == entry:
                return
            if not any(slot):
                break
        else:
            start = token[4] % _WAYS * _WIDTH
        os.pwrite(fd, entry, offset + start)
    except OSError:
        pass


def content_sha256(
    source: Path, scope: object, compute: Callable[[Path, tuple[int, ...]], str],
    *, fresh_read: Callable[[Path], str] | None = None,
) -> str:
    """Check a file at both ends of a cached or fresh digest computation."""
    path = source.resolve(strict=True)
    identity = fingerprint(path)
    # A mutable source can be rewritten within one filesystem tick without
    # changing its stamps. Bypass both the worker and process caches then.
    if fresh_read is not None and time.time_ns() - identity[-1] < _STAMP_TICK_NANOSECONDS:
        token = cached = None
        digest = fresh_read(path)
    else:
        token = key(path, identity, scope)
        cached = lookup(token)
        digest = cached or compute(path, identity)
    if fingerprint(path) != identity or source.resolve(strict=True) != path:
        raise OSError("File changed during verification")
    if cached is None:
        remember(token, digest)
    return digest
