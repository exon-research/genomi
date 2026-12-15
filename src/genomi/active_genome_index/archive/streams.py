"""Shared framing for verified byte streams and unpacked AGI bundles."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
import hashlib
from pathlib import Path

from .catalog import Entry, File, read_manifest, select
from .objects import BLOCK, CHUNK_BYTES, ArchiveError, Store, archive_errors, decoded


class SourceHash:
    """Match identity.source_content_sha256 without materializing a bundle."""

    def __init__(self, *, bundle: bool):
        self._hash = hashlib.sha256()
        if bundle:
            self._hash.update(b"genomi-source-directory-v1\0")

    def start_file(self, relative: str, size: int) -> None:
        if relative:
            name = relative.encode("utf-8")
            self._hash.update(len(name).to_bytes(8, "big"))
            self._hash.update(name)
            self._hash.update(size.to_bytes(8, "big"))

    def update(self, data: bytes) -> None:
        self._hash.update(data)

    def verify(self, expected: str) -> None:
        if self._hash.hexdigest() != expected:
            raise ArchiveError("agi_archive_source_digest_mismatch")


def file_chunks(store: Store, file: File, checksum: SourceHash) -> Iterator[bytes]:
    checksum.start_file(file.relative, file.size)
    remaining = file.size
    for key in file.chunks:
        length = min(remaining, CHUNK_BYTES)
        block = decoded(BLOCK, store.read(key), length)
        if len(block) != length:
            raise ArchiveError("agi_archive_invalid_object")
        checksum.update(block)
        remaining -= length
        yield block
    if remaining:
        raise ArchiveError("agi_archive_invalid_object")


def verify_entries(
    store: Store,
    entries: Iterable[Entry],
    *,
    verified: set[tuple[str, tuple[File, ...]]] | None = None,
) -> None:
    """Check each distinct byte stream once within one verification pass."""
    if verified is None:
        verified = set()
    for entry in entries:
        signature = entry.sha256, entry.files
        if signature in verified:
            continue
        checksum = SourceHash(bundle=entry.bundle)
        for file in entry.files:
            for _ in file_chunks(store, file, checksum):
                pass
        checksum.verify(entry.sha256)
        verified.add(signature)


def iter_bytes(manifest_sha256: str, digest: str) -> Iterator[bytes]:
    """Read a single file. Each block is authenticated by its manifest key.

    Consume to exhaustion for the aggregate source digest check. Callers must
    discard partial results on error. Use restore for directory bundles.
    """
    with archive_errors():
        store = Store()
        entries = select(read_manifest(store, manifest_sha256), [digest])
        entry = entries[0]
        if entry.bundle:
            raise ArchiveError("agi_archive_directory_requires_restore")
        checksum = SourceHash(bundle=False)
        yield from file_chunks(store, entry.files[0], checksum)
        checksum.verify(entry.sha256)


def audit(manifest_sha256: str, *, deep: bool = True, root: Path | None = None) -> dict:
    """Return path-free facts. Shallow checks never attest to data integrity."""
    with archive_errors():
        store = Store(root)
        entries = read_manifest(store, manifest_sha256)
        keys = {key for entry in entries for key in entry.blocks()}
        stored = store.extent(manifest_sha256, manifest=True)
        stored += sum(store.extent(key) for key in keys)
        if deep:
            verify_entries(store, entries)
        return {
            "status": "verified" if deep else "metadata_checked",
            "manifest_sha256": manifest_sha256,
            "source_digests": [entry.sha256 for entry in entries],
            "source_count": len(entries),
            "file_count": sum(len(entry.files) for entry in entries),
            "chunk_count": len(keys),
            "logical_bytes": sum(
                file.size for entry in entries for file in entry.files
            ),
            "stored_bytes": stored,
        }
