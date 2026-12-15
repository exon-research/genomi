"""Verified restoration and exchange with an isolated portable backup."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from ...runtime.private_storage import _fsync_directory
from ..identity import source_content_sha256
from .catalog import Entry, read_manifest, select
from .maintenance import ensure_lease
from .objects import ArchiveError, Store, archive_errors, checked_path
from .streams import SourceHash, audit, file_chunks


def _restore_entry(store: Store, entry: Entry, target: Path) -> None:
    if entry.bundle:
        target.mkdir(mode=0o700)
        for directory in entry.directories:
            (target / directory).mkdir(mode=0o700)
    checksum = SourceHash(bundle=entry.bundle)
    for file in entry.files:
        with (target / file.relative).open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            for block in file_chunks(store, file, checksum):
                output.write(block)
            output.flush()
            os.fsync(output.fileno())
    checksum.verify(entry.sha256)
    if source_content_sha256(target) != entry.sha256:
        raise ArchiveError("agi_archive_restore_digest_mismatch")
    if entry.bundle:
        for folder in reversed(entry.directories):
            _fsync_directory(target / folder)
        _fsync_directory(target)


def restore(
    manifest_sha256: str,
    destination: Path,
    *,
    digests: Iterable[str] | None = None,
) -> dict[str, Path]:
    """Restore into a new private directory. The returned paths are private.

    Same-name inputs from different parents keep anonymous sibling groups.
    All aliases are restored, with one canonical path returned per digest.
    """
    from ...runtime.context.original_moves import MoveError, rename_exclusive

    with archive_errors():
        store = Store()
        destination = checked_path(destination)
        if destination.is_relative_to(store.root.parent):
            raise ArchiveError("agi_archive_unsafe_path")
        if os.path.lexists(destination):
            raise ArchiveError("agi_archive_destination_occupied")
        entries = select(read_manifest(store, manifest_sha256), digests)
        split = len({entry.group for entry in entries}) > 1
        result = {}
        with TemporaryDirectory(dir=destination.parent, prefix=".agi-restore-") as temp:
            staged = Path(temp) / "restored"
            staged.mkdir(mode=0o700)
            for entry in entries:
                folder = staged / str(entry.group) if split else staged
                if split:
                    folder.mkdir(mode=0o700, exist_ok=True)
                _restore_entry(store, entry, folder / entry.name)
                result.setdefault(
                    entry.sha256, destination / folder.relative_to(staged) / entry.name
                )
            if split:
                for folder in staged.iterdir():
                    _fsync_directory(folder)
            _fsync_directory(staged)
            try:
                rename_exclusive(checked_path(staged), checked_path(destination))
            except MoveError as exc:
                if str(exc) == "destination_occupied":
                    raise ArchiveError("agi_archive_destination_occupied") from None
                raise ArchiveError("agi_archive_publish_failed") from None
            _fsync_directory(destination.parent)
        return result


def iter_objects(
    manifest_sha256: str, *, root: Path | None = None
) -> Iterator[tuple[str, Path]]:
    """Enumerate only addressed objects, once each. Verify keys while exporting."""
    with archive_errors():
        store = Store(root)
        entries = read_manifest(store, manifest_sha256)
        seen = set()
        for entry in entries:
            for key in entry.blocks():
                if key not in seen:
                    store.extent(key)
                    yield f"{key[:2]}/{key}", store.path(key)
                    seen.add(key)
        yield f"{manifest_sha256[:2]}/{manifest_sha256}", store.path(manifest_sha256)


def import_objects(manifest_sha256: str, root: Path) -> None:
    """Validate the isolated archive, then publish its exact objects, manifest last."""
    with archive_errors(), ensure_lease():
        audit(manifest_sha256, root=root)
        source = Store(root)
        destination = Store()
        for relative, _ in iter_objects(manifest_sha256, root=root):
            key = relative.split("/")[1]
            destination.put(source.read(key, manifest=key == manifest_sha256))
