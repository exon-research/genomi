"""Private, content-addressed AGI blocks.

A block key hashes its exact encoded bytes. The reader checks both the key and
the uncompressed extent before consuming any payload. A manifest is published
last, so it can never point into an in-progress write.
"""

from __future__ import annotations

from contextlib import contextmanager
import errno
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
import zlib

from isal import isal_zlib

from ...runtime.paths import genomi_data_root
from ...runtime.private_storage import _fsync_directory, ensure_private_directory


CHUNK_BYTES = 8 * 1024 * 1024
MANIFEST_BYTES = 16 * 1024 * 1024
BLOCK = b"AGI data zlib\n"
MANIFEST = b"AGI manifest zlib\n"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_OPEN_READ = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


class ArchiveError(ValueError):
    """Only stable reason codes may leave this boundary."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@contextmanager
def archive_errors():
    try:
        yield
    except ArchiveError:
        raise
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)):
            raise ArchiveError("agi_archive_insufficient_space") from None
        raise ArchiveError("agi_archive_storage_unavailable") from None
    except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
        raise ArchiveError("agi_archive_invalid_data") from None


def digest(value: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ArchiveError("agi_archive_invalid_digest")
    return value


def checked_path(path: Path) -> Path:
    """Reject links before normalizing paths, including links in ancestors."""
    path = Path(path).expanduser().absolute()
    if ".." in path.parts:
        raise ArchiveError("agi_archive_unsafe_path")
    # Preserve macOS system aliases used by tempfile, but no user links.
    if (
        sys.platform == "darwin"
        and len(path.parts) > 2
        and path.parts[1] in {"tmp", "var"}
    ):
        path = Path("/private", *path.parts[1:])
    try:
        parent = path.parent.resolve()
    except RuntimeError:
        raise ArchiveError("agi_archive_unsafe_path") from None
    if path.is_symlink() or parent != path.parent:
        raise ArchiveError("agi_archive_unsafe_path")
    return path


def encoded(tag: bytes, data: bytes) -> bytes:
    try:
        packed = tag + isal_zlib.compress(data, level=1)
    except isal_zlib.error:
        raise ArchiveError("agi_archive_encoding_failed") from None
    if decoded(tag, packed, len(data)) != data:
        raise ArchiveError("agi_archive_encoding_failed")
    return packed


def decoded(tag: bytes, data: bytes, limit: int) -> bytes:
    if not data.startswith(tag):
        raise ArchiveError("agi_archive_invalid_object")
    stream = zlib.decompressobj()
    try:
        raw = stream.decompress(memoryview(data)[len(tag) :], limit + 1)
    except zlib.error:
        raise ArchiveError("agi_archive_invalid_object") from None
    if (
        len(raw) > limit
        or not stream.eof
        or stream.unused_data
        or stream.unconsumed_tail
    ):
        raise ArchiveError("agi_archive_invalid_object")
    return raw


def fingerprint(st: os.stat_result) -> tuple[int, ...]:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


# A file system stamps a change with a coarse clock: two changes within one tick carry the same
# stamps. A person's source file is read only once the tick of its last change has passed, so a
# change during the read is stamped later and seen.
_STAMP_TICK_NANOSECONDS = 50_000_000


def wait_out_stamp_tick(path: Path) -> None:
    unsettled = path.lstat().st_ctime_ns + _STAMP_TICK_NANOSECONDS - time.time_ns()
    if 0 < unsettled <= _STAMP_TICK_NANOSECONDS:
        time.sleep(unsettled / 1_000_000_000)


@contextmanager
def regular_file(path: Path):
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ArchiveError("agi_archive_unsafe_path")
    with os.fdopen(os.open(path, _OPEN_READ), "rb") as handle:
        if fingerprint(os.fstat(handle.fileno())) != fingerprint(before):
            raise ArchiveError("agi_archive_file_changed")
        yield handle
        if fingerprint(path.lstat()) != fingerprint(before):
            raise ArchiveError("agi_archive_file_changed")


class Store:
    """The optional root is the object directory of an isolated backup."""

    def __init__(self, root: Path | None = None, *, create: bool = False):
        if root is not None:
            self.root = checked_path(root)
        else:
            home = checked_path(genomi_data_root())
            self.root = checked_path(home / ".agi-archive" / "objects")
            if create:
                ensure_private_directory(self.root, private_root=home)

    def path(self, key: str) -> Path:
        folder = self.root / digest(key)[:2]
        return checked_path(folder / key)

    def extent(self, key: str, *, manifest: bool = False) -> int:
        try:
            st = self.path(key).lstat()
        except FileNotFoundError:
            raise ArchiveError("agi_archive_missing_object") from None
        if not stat.S_ISREG(st.st_mode):
            raise ArchiveError("agi_archive_unsafe_path")
        # Incompressible input has a small framing overhead.
        limit = MANIFEST_BYTES if manifest else CHUNK_BYTES
        if not 0 < st.st_size <= limit * 2:
            raise ArchiveError("agi_archive_invalid_object")
        return st.st_size

    def read(self, key: str, *, manifest: bool = False) -> bytes:
        size = self.extent(key, manifest=manifest)
        with regular_file(self.path(key)) as handle:
            packed = handle.read(size + 1)
        if len(packed) != size or hashlib.sha256(packed).hexdigest() != key:
            raise ArchiveError("agi_archive_object_digest_mismatch")
        return packed

    def put(self, packed: bytes) -> str:
        """Only publish completed private objects. Concurrent identical writes converge."""
        from ...runtime.context.original_moves import MoveError, rename_exclusive

        key = hashlib.sha256(packed).hexdigest()
        path = self.path(key)
        if not os.path.lexists(path):
            ensure_private_directory(path.parent, private_root=self.root)
            fd, name = tempfile.mkstemp(dir=path.parent, suffix=".pending")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(packed)
                    handle.flush()
                    os.fchmod(handle.fileno(), 0o400)
                    os.fsync(handle.fileno())
                try:
                    rename_exclusive(Path(name), path)
                except MoveError as exc:
                    if str(exc) != "destination_occupied":
                        raise ArchiveError("agi_archive_publish_failed") from None
                else:
                    _fsync_directory(path.parent)
            finally:
                Path(name).unlink(missing_ok=True)
        # Verify persistence, including any reused blocks. A bad existing
        # object cannot be silently consumed or replaced by an ordinary import.
        self.read(key, manifest=packed.startswith(MANIFEST))
        return key
