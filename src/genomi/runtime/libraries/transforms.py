"""Post-download processing steps for the central library manager.

Each ``Transform`` in ``spec.py`` maps to a function here. The manager downloads
raw bytes via ``source_fetch`` then applies the spec's transform before the
source counts as installed. This module owns the file-level mechanics that used
to live in ``static_dependencies`` (FASTA gunzip + ``.fai``), the installer
script (CellMarker XLSX→TSV, tarball extraction, sha256), so there is one place
that knows how a downloaded artifact becomes an installed library.
"""

from __future__ import annotations

import csv
import errno
import gzip
import hashlib
import os
import shutil
import tarfile
import time
import zipfile
from pathlib import Path


try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]


class file_lock:
    """Serialize writers on the current inode. Only export locks are temporary."""

    def __init__(self, path: Path, *, timeout_seconds: float = 7200, temporary: bool = False) -> None:
        self.path = path
        self.timeout_seconds = timeout_seconds
        self.temporary = temporary
        self.fd: int | None = None

    def __enter__(self) -> "file_lock":
        deadline = time.monotonic() + self.timeout_seconds
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        while True:
            fd = os.open(self.path, flags, 0o600)
            try:
                if _try_lock(fd) and _available_for_writer(fd, self.path):
                    self.fd = fd
                    return self
            finally:
                if self.fd is None:
                    os.close(fd)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"timed out waiting for library lock: {self.path}")
            time.sleep(min(0.1, remaining))

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if self.fd is None:
            return
        fd, self.fd = self.fd, None
        try:
            if self.temporary:
                owner = os.fstat(fd)
                if fcntl is not None:
                    self._remove_owned_lock(owner)
        finally:
            os.close(fd)
        if self.temporary and fcntl is None:
            # Windows denies unlink until all handles have closed.
            try:
                self._remove_owned_lock(owner)
            except PermissionError:
                pass

    def _remove_owned_lock(self, owner: os.stat_result) -> None:
        try:
            if os.path.samestat(owner, self.path.lstat()):
                self.path.unlink()
        except FileNotFoundError:
            pass


def _try_lock(fd: int) -> bool:
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise
    return True


def _available_for_writer(fd: int, path: Path) -> bool:
    """An earlier installer can still hold its PID-only lock during an upgrade."""
    try:
        if not os.path.samestat(os.fstat(fd), path.stat()):
            return False
    except FileNotFoundError:
        return False
    owner = os.read(fd, 32)
    if not owner:
        return True
    if not owner.isdigit() or not 0 < int(owner) < 2**31:
        return False
    if os.name == "nt":
        # A signal-zero probe is not a liveness check on Windows.
        return False
    try:
        os.kill(int(owner), 0)
    except ProcessLookupError:
        os.ftruncate(fd, 0)
        return True
    except PermissionError:
        return False
    return False


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def verify_sha256(path: Path, expected: str) -> None:
    """Raise ``ValueError`` if ``path`` does not hash to ``expected``."""
    actual = sha256_file(path)
    if actual.lower() != expected.lower():
        raise ValueError(f"checksum mismatch for {path}: expected {expected}, got {actual}")


def read_header_value(path: Path, key: str) -> str | None:
    """The value of the ``##key=value`` line in a text file's leading header.

    Reads plain or gzipped text and stops at the first line that is not a
    ``##`` header, so a multi-gigabyte library costs a few lines.
    """
    prefix = f"##{key}="
    opener = gzip.open if path.suffix == ".gz" else open
    try:
        with opener(path, "rt", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.startswith("##"):
                    return None
                if line.startswith(prefix):
                    return line[len(prefix) :].strip() or None
    except (OSError, EOFError):
        return None
    return None


def gunzip_faidx(gz_path: Path, fasta_out: Path, fai_out: Path) -> None:
    """Expand and index a reference in its unpublished staging directory."""
    fasta_out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(gz_path, "rb") as source, fasta_out.open("wb") as target:
        shutil.copyfileobj(source, target)
    write_fasta_index(fasta_out, fai_out)


def write_fasta_index(fasta: Path, output: Path) -> None:
    import pysam

    try:
        pysam.faidx("--fai-idx", str(output), str(fasta))
    except pysam.SamtoolsError as exc:
        raise ValueError("Unable to index the reference FASTA.") from exc


def xlsx_to_tsv(source: Path, output: Path) -> None:
    """Normalize the CellMarker 2.0 human XLSX export to a Genomi marker TSV."""
    from openpyxl import load_workbook

    from .registry import CELLMARKER_HUMAN_HOME

    output.parent.mkdir(parents=True, exist_ok=True)
    workbook = load_workbook(source, read_only=True, data_only=True)
    worksheet = workbook[workbook.sheetnames[0]]
    rows = worksheet.iter_rows(values_only=True)
    header = [str(value or "").strip() for value in next(rows)]
    header_index = {name.lower(): index for index, name in enumerate(header)}

    def value(row: tuple[object, ...], name: str) -> str:
        index = header_index.get(name.lower())
        if index is None or index >= len(row):
            return ""
        return str(row[index] or "").strip()

    tmp = output.with_name(output.name + ".partial")
    with tmp.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "cell_type",
                "gene_symbol",
                "marker",
                "lineage_context",
                "marker_strength",
                "record_id",
                "reference",
            ],
            delimiter="\t",
        )
        writer.writeheader()
        for row_number, row in enumerate(rows, start=2):
            cell_type = value(row, "cell_name")
            gene_symbol = value(row, "Symbol") or value(row, "marker")
            if not cell_type or not gene_symbol:
                continue
            writer.writerow(
                {
                    "cell_type": cell_type,
                    "gene_symbol": gene_symbol,
                    "marker": value(row, "marker"),
                    "lineage_context": value(row, "tissue_type") or value(row, "tissue_class"),
                    "marker_strength": value(row, "cancer_type") or value(row, "cell_type"),
                    "record_id": value(row, "cellontology_id") or f"CellMarker2.0:{row_number}",
                    "reference": CELLMARKER_HUMAN_HOME,
                }
            )
    tmp.replace(output)


def verify_executable_jar(path: Path) -> None:
    """Reject an error page, incomplete archive or non-executable JAR before publication."""
    try:
        with zipfile.ZipFile(path) as archive:
            manifest = archive.read("META-INF/MANIFEST.MF")
            if not any(line.startswith(b"Main-Class: ") for line in manifest.splitlines()) or archive.testzip():
                raise ValueError("Invalid executable JAR")
    except (KeyError, zipfile.BadZipFile) as exc:
        raise ValueError("Invalid executable JAR") from exc


def extract_named_binary(
    tarball: Path, install_dir: Path, binary_name: str, *, compression: str = "bz2", companions: tuple[str, ...] = (),
) -> Path:
    """Extract an aligner and all executables selected by its launcher."""
    install_dir.mkdir(parents=True, exist_ok=True)
    names = {binary_name, *companions}
    found: set[str] = set()
    with tarfile.open(tarball, f"r:{compression}") as tar:
        for member in tar:
            name = Path(member.name).name
            if not member.isfile() or name not in names:
                continue
            if name in found or member.size == 0:
                raise ValueError(f"Invalid binary in the aligner release: {name}")
            member.name = name
            tar.extract(member, install_dir, filter="data")
            (install_dir / name).chmod(0o755)
            found.add(name)
    if missing := names - found:
        raise ValueError(f"Missing aligner executables: {', '.join(sorted(missing))}")
    return install_dir / binary_name


def extract_flat_tarball(tarball: Path, target_dir: Path, *, compression: str = "gz") -> list[str]:
    """Extract every file from a tarball into ``target_dir``, flattening any
    leading directory. Used for the ancestry reference panel. Returns the list
    of extracted file names."""
    target_dir.mkdir(parents=True, exist_ok=True)
    names: list[str] = []
    with tarfile.open(tarball, f"r:{compression}") as tar:
        members = [m for m in tar.getmembers() if m.isfile()]
        if not members:
            raise ValueError(f"tarball is empty: {tarball}")
        for member in members:
            name = Path(member.name).name  # flatten leading panel-NNN/ directory
            if not name:
                continue
            member.name = name
            tar.extract(member, target_dir, filter="data")
            names.append(name)
    return names
