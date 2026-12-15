"""Protect registration and reclaim only unreferenced, verified AGI objects."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
import os
from pathlib import Path
import re
import threading

try:
    import fcntl
except ImportError:
    fcntl = None

from ...runtime.private_storage import _fsync_directory
from .catalog import read_manifest
from .objects import (
    BLOCK,
    CHUNK_BYTES,
    MANIFEST,
    ArchiveError,
    Store,
    archive_errors,
    decoded,
    digest,
    fingerprint,
)
from .streams import verify_entries

_held = threading.local()


@contextmanager
def _lease(store: Store, *, exclusive: bool) -> Iterator[None]:
    """The object directory itself is the lock inode. Never unlink a lock file."""
    key = os.getpid(), store.root
    active = getattr(_held, "active", set())
    if key in active:
        if exclusive:
            raise ArchiveError("agi_archive_lease_conflict")
        yield
        return
    if fcntl is None:
        if exclusive:
            raise ArchiveError("agi_archive_exclusive_lock_unavailable")
        yield
        return
    with archive_errors():
        fd = os.open(store.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with archive_errors():
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            if not os.path.samestat(os.fstat(fd), store.root.lstat()):
                raise ArchiveError("agi_archive_unsafe_path")
        _held.active = active | {key}
        yield
    finally:
        _held.active = active
        os.close(fd)


@contextmanager
def ensure_lease() -> Iterator[None]:
    """Hold from before capture/import until registration commits.

    Always acquire this shared lease before the authority lock. Nested calls on
    the same thread share the outer lock, including archive writer internals.
    """
    with archive_errors():
        store = Store(create=True)
    with _lease(store, exclusive=False):
        yield


def _keys(store: Store) -> Iterator[str]:
    """Skip unrelated files. A misplaced or unsafe object blocks collection."""
    for directory in store.root.iterdir():
        if not re.fullmatch("[0-9a-f]{2}", directory.name):
            continue
        if directory.is_symlink() or not directory.is_dir():
            raise ArchiveError("agi_archive_unsafe_path")
        with os.scandir(directory) as entries:
            for item in entries:
                if not re.fullmatch("[0-9a-f]{64}", item.name):
                    continue
                if not item.name.startswith(directory.name) or not item.is_file(
                    follow_symlinks=False
                ):
                    raise ArchiveError("agi_archive_unsafe_path")
                yield item.name


def _references(store: Store, manifests: set[str]) -> set[str]:
    live = manifests.copy()
    verified = set()
    for manifest in manifests:
        entries = read_manifest(store, manifest)
        verify_entries(store, entries, verified=verified)
        for entry in entries:
            live.update(entry.blocks())
    return live


def collect(
    references_fn: Callable[[], Iterable[str]],
    *,
    dry_run: bool = True,
    root: Path | None = None,
) -> dict:
    """Use a fresh, authoritative all-snapshot inventory under an exclusive lock.

    The caller must reject missing or invalid registry state. An unknown
    reference, invalid object or failed callback aborts before any unlink.
    """
    with archive_errors():
        if type(dry_run) is not bool:
            raise ArchiveError("agi_archive_invalid_data")
        store = Store(root, create=True)
        with _lease(store, exclusive=True):
            references = references_fn()
            if isinstance(references, (str, bytes, Mapping)):
                raise ArchiveError("agi_archive_invalid_references")
            manifests = {digest(key) for key in references}
            live = _references(store, manifests)
            retained_bytes = sum(store.extent(k, manifest=k in manifests) for k in live)
            garbage = []
            unreferenced_bytes = 0
            for key in _keys(store):
                if key in live:
                    continue
                path = store.path(key)
                identity = fingerprint(path.lstat())
                data = store.read(key, manifest=True)
                is_manifest = data.startswith(MANIFEST)
                if is_manifest:
                    verify_entries(store, read_manifest(store, key))
                else:
                    if len(data) > CHUNK_BYTES * 2:
                        raise ArchiveError("agi_archive_invalid_object")
                    decoded(BLOCK, data, CHUNK_BYTES)
                garbage.append((is_manifest, key, identity))
                unreferenced_bytes += len(data)
            if not dry_run:
                # Manifests go first so an interruption cannot leave one
                # pointing at partially reclaimed blocks.
                for _, key, identity in sorted(garbage, reverse=True):
                    path = store.path(key)
                    if fingerprint(path.lstat()) != identity:
                        raise ArchiveError("agi_archive_file_changed")
                    path.unlink()
                    _fsync_directory(path.parent)
            return {
                "status": "planned" if dry_run else "collected",
                "referenced_manifest_count": len(manifests),
                "retained_object_count": len(live),
                "retained_bytes": retained_bytes,
                "unreferenced_object_count": len(garbage),
                "unreferenced_bytes": unreferenced_bytes,
                "removed_object_count": 0 if dry_run else len(garbage),
                "removed_bytes": 0 if dry_run else unreferenced_bytes,
            }
