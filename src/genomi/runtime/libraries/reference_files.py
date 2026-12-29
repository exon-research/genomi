"""A managed FASTA, its index and receipt change through one directory link."""

from __future__ import annotations

import filecmp
import shutil
import tempfile
from pathlib import Path

from ..external import file_metadata, read_manifest
from ..source_fetch import manifest_path
from .transforms import sha256_file


def _current(fasta: Path) -> Path:
    return fasta.with_name(f".{fasta.name}.current")


def _files(fasta: Path) -> tuple[Path, Path, Path]:
    return fasta, Path(f"{fasta}.fai"), manifest_path(fasta)


def installed_pair(fasta: Path) -> tuple[Path, Path] | None:
    """Pin the directory once so a concurrent refresh cannot split a reader's pair."""
    current = _current(fasta)
    managed = False
    if current.is_symlink():
        directory = current.resolve()
        managed = directory.name.startswith("release-")
        if managed and any(not entry.is_symlink() or entry.readlink() != Path(current.name) / entry.name for entry in _files(fasta)):
            return None
        fasta = directory / fasta.name
    _, index, receipt = _files(fasta)
    if not fasta.is_file() or not index.is_file():
        return None
    if not managed and not receipt.exists():
        return fasta, index
    manifest = read_manifest(receipt)
    if not isinstance(manifest, dict):
        return None
    stat = file_metadata(fasta)
    recorded = manifest.get("file")
    if not isinstance(recorded, dict) or any(recorded.get(k) != stat[k] for k in ("size_bytes", "mtime_utc")):
        return None
    if managed and manifest.get("generation") != fasta.parent.name:
        return None
    if "index_sha256" in manifest:
        if manifest["index_sha256"] != sha256_file(index):
            return None
    elif managed or not _index_covers_file(index, stat["size_bytes"]):
        return None
    return fasta, index


def _index_covers_file(index: Path, size: int) -> bool:
    """Check the final indexed byte of a pre-existing, unversioned installation."""
    try:
        last = index.read_text(encoding="ascii").splitlines()[-1].split("\t")
        length, offset, bases, width = map(int, last[1:])
        if min(length, offset, bases) <= 0 or width < bases:
            return False
        rows, column = divmod(length - 1, bases)
        remaining = size - (offset + rows * width + column + 1)
        return remaining in (0, width - bases)
    except (IndexError, OSError, ValueError):
        return False


def _switch(link: Path, target: Path, scratch: Path) -> None:
    staged = scratch / link.name
    staged.symlink_to(target, target_is_directory=link.name.endswith(".current"))
    staged.replace(link)


def identical_reference(fasta: Path, output: Path) -> Path | None:
    """Preserve the path of an identical managed pair, even across forced downloads."""
    try:
        installed = installed_pair(fasta)
        if installed is None or installed[0].parent.parent != output.resolve().parent.parent:
            return None
        old, index = installed
        if not old.parent.name.startswith("release-"):
            return None
        if filecmp.cmp(index, _files(output)[1], shallow=False) and filecmp.cmp(old, output, shallow=False):
            return old
    except OSError:
        # A damaged previous generation must not prevent a repair.
        return None
    return None


def publish(fasta: Path, staged: Path) -> None:
    """Retarget all three names together, including on upgrade from ordinary files."""
    current = _current(fasta)
    files = _files(fasta)
    staged = staged.resolve()
    with tempfile.TemporaryDirectory(dir=fasta.parent) as tmp:
        scratch = Path(tmp)
        if not current.is_symlink() and any(path.is_file() for path in files):
            # Until the first switch the new aliases must still serve the old bytes.
            previous = Path(tempfile.mkdtemp(prefix="previous-", dir=staged.parent))
            try:
                for path in files:
                    if path.is_file():
                        (previous / path.name).hardlink_to(path.resolve())
                _switch(current, previous.relative_to(fasta.parent.resolve()), scratch)
            except BaseException:
                if current.resolve() != previous:
                    shutil.rmtree(previous, ignore_errors=True)
                raise
        for path in files:
            alias = Path(current.name) / path.name
            if not path.is_symlink() or path.readlink() != alias:
                _switch(path, alias, scratch)
        # Active Genome Index contexts store the resolved pair for future reads.
        # Publishing a newer assembly revision cannot retire that pair.
        _switch(current, staged.relative_to(fasta.parent.resolve()), scratch)
