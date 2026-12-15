"""Canonical, path-free source inventory for the optional AGI byte archive.

Only basenames and relative paths inside a directory bundle are represented.
Groups preserve colliding names from different folders without storing their
original locations. The bounded manifest stores ~67 bytes per 8 MiB chunk.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
import json
from pathlib import PurePosixPath
import unicodedata

from .objects import (
    CHUNK_BYTES,
    MANIFEST,
    MANIFEST_BYTES,
    ArchiveError,
    Store,
    decoded,
    digest,
    encoded,
)


def _invalid():
    raise ArchiveError("agi_archive_invalid_manifest")


def name_key(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def relative_name(value: str, *, single: bool = False) -> str:
    if (
        not isinstance(value, str)
        or not value
        or any(char in value for char in ("\0", "\\", ":"))
    ):
        raise ArchiveError("agi_archive_unsafe_path")
    value.encode("utf-8")  # reject malformed Unicode
    parts = value.split("/")
    if (single and len(parts) != 1) or any(item in {"", ".", ".."} for item in parts):
        raise ArchiveError("agi_archive_unsafe_path")
    return value


@dataclass(frozen=True, repr=False)
class File:
    relative: str
    size: int
    chunks: tuple[str, ...]


@dataclass(frozen=True, repr=False)
class Entry:
    group: int
    name: str
    sha256: str
    files: tuple[File, ...]
    directories: tuple[str, ...]

    @property
    def bundle(self) -> bool:
        return not self.files or self.files[0].relative != ""

    def blocks(self):
        for file in self.files:
            yield from file.chunks


def _validated(item: dict) -> Entry:
    if not isinstance(item, dict) or set(item) != {
        "group",
        "name",
        "sha256",
        "files",
        "directories",
    }:
        _invalid()
    group = item["group"]
    if (
        type(group) is not int
        or group < 0
        or not isinstance(item["directories"], list)
        or not isinstance(item["files"], list)
    ):
        _invalid()
    name = relative_name(item["name"], single=True)
    key = digest(item["sha256"])
    directories: set[str] = set()
    names: set[str] = set()
    files: list[File] = []

    def check_path(raw: str) -> None:
        path = PurePosixPath(relative_name(raw))
        folded = name_key(raw)
        if folded in names or (
            path.parent != PurePosixPath(".") and str(path.parent) not in directories
        ):
            _invalid()
        names.add(folded)

    for directory in item["directories"]:
        check_path(directory)
        directories.add(directory)
    previous = ()
    for file in item["files"]:
        if not isinstance(file, dict) or set(file) != {"relative", "size", "chunks"}:
            _invalid()
        relative, size, chunks = file["relative"], file["size"], file["chunks"]
        if relative == "":
            if directories or len(item["files"]) != 1:
                _invalid()
        else:
            check_path(relative)
            parts = PurePosixPath(relative).parts
            if parts <= previous:
                _invalid()
            previous = parts
        if (
            type(size) is not int
            or size < 0
            or not isinstance(chunks, list)
            or len(chunks) != (size + CHUNK_BYTES - 1) // CHUNK_BYTES
        ):
            _invalid()
        files.append(File(relative, size, tuple(digest(k) for k in chunks)))
    if not files:
        _invalid()
    return Entry(group, name, key, tuple(files), tuple(item["directories"]))


def _serialize(entries: tuple[Entry, ...]) -> bytes:
    raw = json.dumps(
        entries, default=vars, separators=(",", ":"), sort_keys=True
    ).encode("ascii")
    if len(raw) > MANIFEST_BYTES:
        raise ArchiveError("agi_archive_manifest_too_large")
    return raw


def read_manifest(store: Store, key: str) -> tuple[Entry, ...]:
    raw = decoded(MANIFEST, store.read(key, manifest=True), MANIFEST_BYTES)
    items = json.loads(raw)
    if not isinstance(items, list) or not items:
        _invalid()
    entries = tuple(_validated(item) for item in items)
    names = [(entry.group, name_key(entry.name)) for entry in entries]
    groups = {entry.group for entry in entries}
    if (
        names != sorted(set(names))
        or groups != set(range(len(groups)))
        or _serialize(entries) != raw
    ):
        _invalid()
    return entries


def merge_groups(groups: Iterable[Iterable[Entry]]) -> tuple[Entry, ...]:
    """Keep siblings together. Exact repeats already in one lane cost nothing."""
    lanes: list[dict[str, Entry]] = []
    for group in groups:
        items = tuple(group)
        names = {name_key(entry.name) for entry in items}
        if len(names) != len(items):
            raise ArchiveError("agi_archive_name_collision")
        for lane in lanes:
            if all(
                name_key(e.name) not in lane
                or replace(lane[name_key(e.name)], group=e.group) == e
                for e in items
            ):
                break
        else:
            lane = {}
            lanes.append(lane)
        for entry in items:
            lane.setdefault(name_key(entry.name), entry)
    return tuple(
        replace(lane[k], group=i) for i, lane in enumerate(lanes) for k in sorted(lane)
    )


def select(
    entries: tuple[Entry, ...], digests: Iterable[str] | None
) -> tuple[Entry, ...]:
    if digests is None:
        return entries
    wanted = {digest(key) for key in digests}
    if not wanted or not wanted.issubset(e.sha256 for e in entries):
        raise ArchiveError("agi_archive_unknown_source")
    return tuple(e for e in entries if e.sha256 in wanted)


def publish(store: Store, entries: tuple[Entry, ...]) -> str:
    if not entries:
        raise ArchiveError("agi_archive_empty")
    payload = encoded(MANIFEST, _serialize(entries))
    return store.put(payload)
