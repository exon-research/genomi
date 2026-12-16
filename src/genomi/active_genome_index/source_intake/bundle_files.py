"""Read a .genome manifest and provide seekable parquet partitions to DuckDB."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import shutil
import tarfile
import tempfile
from typing import Iterator
import zipfile

from ..import_space import require_capacity
from .detection import _normalized_archive_member_name


@dataclass(frozen=True)
class BundleFiles:
    source: Path
    prefix: str | None

    @contextmanager
    def _archive(self):
        if zipfile.is_zipfile(self.source):
            with zipfile.ZipFile(self.source) as archive:
                yield archive.infolist(), archive.open
        else:
            with tarfile.open(self.source) as archive:
                yield archive.getmembers(), archive.extractfile

    def _members(self, entries):
        root = PurePosixPath(self.prefix or ".")
        members = {}
        for entry in entries:
            if isinstance(entry, tarfile.TarInfo):
                if not (entry.isfile() or entry.isdir()):
                    raise ValueError(f"unsafe tar member type in .genome bundle: {entry.name}")
                name, directory = entry.name, entry.isdir()
            else:
                name, directory = entry.filename, entry.is_dir()
            path = PurePosixPath(name.replace("\\", "/"))
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"unsafe archive member path in .genome bundle: {name}")
            if directory:
                continue
            path = PurePosixPath(_normalized_archive_member_name(name))
            if not path.is_relative_to(root):
                continue
            relative = path.relative_to(root)
            if relative in members:
                raise ValueError("ambiguous_genome_archive")
            members[relative] = entry
        return members

    def manifest(self) -> str:
        if self.source.is_dir():
            return (self.source / "manifest.json").read_text(encoding="utf-8")
        with self._archive() as (entries, read):
            manifest = self._members(entries).get(PurePosixPath("manifest.json"))
            if manifest is None:
                raise ValueError("missing_genome_manifest")
            with read(manifest) as f:
                return f.read().decode("utf-8")

    def parquet(self, work: Path) -> Iterator[Path]:
        """Keep hive partition names. Close each query before reclaiming its one file."""
        if self.source.is_dir():
            for path in sorted((self.source / "variants.parquet").rglob("*.parquet")):
                if _included(path):
                    yield path
            return
        with self._archive() as (entries, read), tempfile.TemporaryDirectory(dir=work) as tmp:
            for relative, entry in sorted(self._members(entries).items()):
                if not relative.is_relative_to("variants.parquet") or not _included(relative):
                    continue
                # A member name must never be able to address another drive or
                # create a wildcard that DuckDB could interpret as a file list.
                if any(any(c in part for c in ":*?[") for part in relative.parts):
                    raise ValueError("invalid_genome_partition_name")
                require_capacity(entry.size if isinstance(entry, tarfile.TarInfo) else entry.file_size)
                target = Path(tmp) / relative
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with read(entry) as stream, target.open("xb") as out:
                    shutil.copyfileobj(stream, out, length=1024 * 1024)
                yield target
                target.unlink()


def _included(path: PurePosixPath) -> bool:
    return (path.suffix == ".parquet" and not path.name.startswith(".")
            and not any(part.startswith("__MACOSX") for part in path.parts))
