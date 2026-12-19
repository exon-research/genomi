"""Capture explicitly selected AGI inputs without moving or altering them."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import groupby
import os
import re
from pathlib import Path, PurePosixPath
import stat

from ...runtime.paths import ORIGINALS
from ..identity import source_content_sha256
from ..source_intake.detection import is_genome_bundle_directory
from .catalog import (
    Entry,
    File,
    merge_groups,
    name_key,
    publish,
    read_manifest,
    relative_name,
    select,
)
from .maintenance import ensure_lease
from .objects import (
    BLOCK,
    CHUNK_BYTES,
    MANIFEST_BYTES,
    ArchiveError,
    Store,
    archive_errors,
    checked_path,
    digest,
    encoded,
    fingerprint,
    regular_file,
    wait_out_stamp_tick,
)
from .streams import SourceHash, verify_entries


@dataclass
class _Budget:
    """Bound the inventory before serializing the exact final manifest."""

    remaining: int = MANIFEST_BYTES

    def reserve(self, name: str, size: int = 0) -> None:
        chunks = (size + CHUNK_BYTES - 1) // CHUNK_BYTES
        self.remaining -= len(name.encode("utf-8")) + 32 + 67 * chunks
        if self.remaining < 0:
            raise ArchiveError("agi_archive_manifest_too_large")


def _inventory(path: Path, budget: _Budget):
    """Record stable file identities, rejecting links and non-regular files."""
    files = {}
    directories = {}
    pending = [path]
    while pending:
        target = pending.pop()
        relative = target.relative_to(path).as_posix() if target != path else ""
        info = checked_path(target).lstat()
        if stat.S_ISREG(info.st_mode):
            budget.reserve(relative, info.st_size)
            files[relative] = fingerprint(info)
        elif stat.S_ISDIR(info.st_mode):
            budget.reserve(relative)
            directories[relative] = fingerprint(info)
            names = set()
            with os.scandir(target) as children:
                for child in children:
                    key = name_key(relative_name(child.name, single=True))
                    if key in names:
                        raise ArchiveError("agi_archive_name_collision")
                    names.add(key)
                    if len(pending) * 32 > budget.remaining:
                        raise ArchiveError("agi_archive_manifest_too_large")
                    pending.append(Path(child.path))
        else:
            raise ArchiveError("agi_archive_unsafe_path")
    return files, directories


def _capture(
    store: Store,
    path: Path,
    expected: str,
    budget: _Budget,
    known: dict[str, Entry],
) -> Entry:
    if path.is_dir() and not is_genome_bundle_directory(path):
        raise ArchiveError("agi_archive_unsupported_directory")
    if path.is_file():
        wait_out_stamp_tick(path)
    files, directories = _inventory(path, budget)
    # Reuse the intake's stat-keyed digest for ordinary files. An incorrect
    # selection must not introduce any new blocks to the object store.
    if source_content_sha256(path) != expected:
        raise ArchiveError("agi_archive_source_digest_mismatch")
    # Verified aliases reuse the existing stream without re-encoding it. A
    # directory's empty subfolders are not in its content digest, so always
    # preserve the full directory inventory independently.
    if not directories and expected in known:
        if files[""] != fingerprint(checked_path(path).lstat()):
            raise ArchiveError("agi_archive_file_changed")
        return Entry(0, path.name, expected, known[expected].files, ())
    checksum = SourceHash(bundle=bool(directories))
    parts = []
    for relative in sorted(files, key=lambda name: PurePosixPath(name).parts):
        item = checked_path(path / relative)
        with regular_file(item) as handle:
            info = os.fstat(handle.fileno())
            if fingerprint(info) != files[relative]:
                raise ArchiveError("agi_archive_file_changed")
            checksum.start_file(relative, info.st_size)
            chunks = []
            remaining = info.st_size
            while remaining:
                length = min(CHUNK_BYTES, remaining)
                block = handle.read(length)
                if len(block) != length:
                    raise ArchiveError("agi_archive_file_changed")
                checksum.update(block)
                chunks.append(store.put(encoded(BLOCK, block)))
                remaining -= length
            if handle.read(1):
                raise ArchiveError("agi_archive_file_changed")
        parts.append(File(relative, info.st_size, tuple(chunks)))
    checksum.verify(expected)
    if (files, directories) != _inventory(path, _Budget()):
        raise ArchiveError("agi_archive_file_changed")
    folders = tuple(sorted(relative for relative in directories if relative))
    entry = Entry(0, path.name, expected, tuple(parts), folders)
    if not entry.bundle:
        known[expected] = entry
    return entry


def capture(
    files: list[tuple[Path, str]],
    *,
    parent: str | None = None,
    parent_digests: Iterable[str] | None = None,
    reuse: str | None = None,
) -> str:
    """Seal new inputs and retained parent entries in a standalone manifest.

    Interrupted writes leave only completed immutable blocks. Retrying reuses
    them and publishes the manifest once the entire selection checks out.
    """
    with archive_errors(), ensure_lease():
        store = Store()
        retained = ()
        if parent is not None:
            retained = select(read_manifest(store, parent), parent_digests)
        elif parent_digests is not None:
            raise ArchiveError("agi_archive_unknown_source")
        verify_entries(store, retained)
        known = {entry.sha256: entry for entry in retained if not entry.bundle}
        # Reopening the same revision under a new delivery name must keep
        # the original extraction layout. Validate even the aliases against
        # the input rules and check bundle subdirectories, including empty ones.
        previous = read_manifest(store, reuse) if reuse else ()
        known.update({e.sha256: e for e in previous if not e.bundle})
        groups = [
            tuple(siblings)
            for _, siblings in groupby(retained, key=lambda entry: entry.group)
        ]
        inputs = defaultdict(dict)
        budget = _Budget()
        for source, key in files:
            path = checked_path(source)
            # Only user-moved deliveries may be archived from a Genomi home.
            # A database, a manifest or the archive itself is never an input.
            home = store.root.parent
            moved = (path.parent.parent == home / ORIGINALS
                     and re.fullmatch(r"[a-f0-9]{24}", path.parent.name))
            if (path.is_relative_to(home) and not moved) or store.root.is_relative_to(path):
                raise ArchiveError("agi_archive_unsafe_path")
            relative_name(path.name, single=True)
            if path in inputs[path.parent] and inputs[path.parent][path] != key:
                raise ArchiveError("agi_archive_source_digest_mismatch")
            inputs[path.parent][path] = digest(key)

        def order(batch):
            return sorted((p.name, sha) for p, sha in batch.items())

        for batch in sorted(inputs.values(), key=order):
            group = []
            for path, key in batch.items():
                budget.reserve(path.name)
                group.append(_capture(store, path, key, budget, known))
            groups.append(group)
        if reuse:
            def contents(items):
                return {(entry.sha256, entry.directories, entry.files) for entry in items}

            if contents(e for group in groups for e in group) != contents(previous):
                raise ArchiveError("agi_archive_source_digest_mismatch")
            return reuse
        return publish(store, merge_groups(groups))
