"""Content-based stream resolution for genome intake.

Every genome source reaches us as *some bytes on disk*. Those bytes may be a
bare file, or wrapped in one or more layers: single-file compression (gzip /
bzip2 / xz) or an archive (zip / tar, themselves possibly compressed). The file
name is an unreliable witness — WGS deliverables are routinely renamed, and PGP
public uploads arrive as ``.txt``, ``.zip``, ``.tar.gz``, ``.tsv.bz2`` with no
consistent convention.

This module is the one place that peels those layers. It decides the wrapping
from *content* (magic bytes for bare files, archive table-of-contents for
members) and hands callers a decompressed stream over the genomic payload —
binary for sniffing/parsers, or text for the line-oriented array/VCF readers.
Detection and the array parsers both go through here, so "look at the content,
not the name" is enforced in a single spot.
"""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import tarfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator, TextIO

# Magic-byte signatures for the single-file compressors we transparently peel.
_GZIP_MAGIC = b"\x1f\x8b"
_BZIP2_MAGIC = b"BZh"
_XZ_MAGIC = b"\xfd7zXZ\x00"

_SIDECAR_SUFFIXES = (
    ".pdf", ".html", ".htm", ".json", ".md", ".xml", ".log", ".png", ".jpg", ".jpeg", ".rtf", ".doc", ".docx",
    ".tbi", ".csi", ".bai", ".crai", ".md5", ".sha1", ".sha256", ".sha512",
)
_SIDECAR_NAMES = {
    "readme", "readme.txt", "license", "license.txt", "licence", "licence.txt", "manifest.txt",
    "checksums.txt", "samplesheet.csv", ".ds_store",
}


def _read_head(path: Path, size: int = 8) -> bytes:
    try:
        with path.open("rb") as handle:
            return handle.read(size)
    except OSError:
        return b""


def _looks_like_zip(path: Path) -> bool:
    # is_zipfile reads the end-of-central-directory record, so an empty or
    # truncated file is correctly rejected.
    try:
        return zipfile.is_zipfile(path)
    except OSError:
        return False


def _looks_like_tar(path: Path) -> bool:
    # is_tarfile transparently recognizes plain, gzip, bzip2, and xz tarballs.
    try:
        return tarfile.is_tarfile(path)
    except (OSError, tarfile.TarError):
        return False


def _compression_of(head: bytes) -> str | None:
    """Classify a *bare* file's single-file compression from its magic bytes."""
    if head.startswith(_GZIP_MAGIC):
        return "gzip"
    if head.startswith(_BZIP2_MAGIC):
        return "bzip2"
    if head.startswith(_XZ_MAGIC):
        return "xz"
    return None


def _sidecar_name(name: str) -> bool:
    path = Path(name.replace("\\", "/").lower())
    return ("__macosx" in path.parts or path.name.startswith("._")
            or path.name in _SIDECAR_NAMES or path.name.endswith(_SIDECAR_SUFFIXES))


def _sidecar_head(stream: BinaryIO, limit: int) -> bytes:
    head = stream.read(4)
    # Real Parquet partitions do not need a full text preview.
    return head if head == b"PAR1" else head + stream.read(limit - len(head))


def _sidecar_heads(path: Path, names: set[str], limit: int) -> Iterator[tuple[str, bytes]]:
    """Inspect candidate sidecars in one pass even for compressed tar archives."""
    if _looks_like_zip(path):
        with zipfile.ZipFile(path) as archive:
            for name in names:
                with archive.open(name) as raw, _wrap_member_compression(raw, name) as stream:
                    yield name, _sidecar_head(stream, limit)
        return
    with tarfile.open(path) as archive:
        for member in archive:
            if member.isfile() and member.name in names:
                raw = archive.extractfile(member)
                if raw is None:
                    raise ValueError("unreadable_archive_member")
                with raw, _wrap_member_compression(raw, member.name) as stream:
                    yield member.name, _sidecar_head(stream, limit)


def archive_payloads(path: Path, names: list[str], *, bundle_members: set[str] | None = None) -> list[str]:
    """A sidecar name is a hint. An actual genomic payload always counts."""
    if len(names) != len(set(names)):
        # A lookup by name could otherwise read only the last duplicate.
        raise ValueError("ambiguous_genome_archive")
    sidecars = {name for name in names if _sidecar_name(name)}
    if bundle_members:
        sidecars.update(bundle_members)
    if not sidecars:
        return names
    from .source_intake.detection import _PROBE_BYTES, _classify_payload, _content_probe

    ignored = set()
    for name, head in _sidecar_heads(path, sidecars, _PROBE_BYTES):
        if _classify_payload(_content_probe(head, path, name)) is None:
            ignored.add(name)
    return [name for name in names if name not in ignored]


def _select_member(path: Path, names: list[str]) -> str | None:
    payloads = archive_payloads(path, names)
    if len(payloads) > 1:
        raise ValueError("ambiguous_genome_archive")
    return payloads[0] if payloads else None


def archive_member_names(path: Path) -> list[str]:
    """Names of regular archive members, preserving archive paths."""
    if _looks_like_zip(path):
        with zipfile.ZipFile(path) as archive:
            return [info.filename for info in archive.infolist() if not info.is_dir()]
    if _looks_like_tar(path):
        with tarfile.open(path) as archive:
            return [member.name for member in archive.getmembers() if member.isfile()]
    return []


def select_archive_member(path: Path) -> str | None:
    """Return a unique payload name, or refuse to choose between multiple inputs."""
    return _select_member(path, archive_member_names(path))


def _wrap_member_compression(stream: BinaryIO, member_name: str) -> BinaryIO:
    """Peel a member's own compression by content, with its name as a fallback."""
    buffered = io.BufferedReader(stream)
    try:
        head = buffered.peek(6)[:6]
    except OSError:
        head = b""
    if head.startswith(_GZIP_MAGIC):
        return gzip.GzipFile(fileobj=buffered)  # type: ignore[return-value]
    if head.startswith(_BZIP2_MAGIC):
        return bz2.BZ2File(buffered)  # type: ignore[return-value]
    if head.startswith(_XZ_MAGIC):
        return lzma.LZMAFile(buffered)  # type: ignore[return-value]
    lowered = member_name.lower()
    if lowered.endswith((".gz", ".bgz")):
        return gzip.GzipFile(fileobj=buffered)  # type: ignore[return-value]
    if lowered.endswith(".bz2"):
        return bz2.BZ2File(buffered)  # type: ignore[return-value]
    if lowered.endswith(".xz"):
        return lzma.LZMAFile(buffered)  # type: ignore[return-value]
    return buffered


@contextmanager
def open_archive_member_raw(source_path: Path, member_name: str) -> Iterator[BinaryIO]:
    """Yield an archive member exactly as stored, without peeling member compression.

    This is for binary containers such as BAM/CRAM where BGZF/gzip bytes are
    part of the file format. Text payload callers should continue using
    ``open_genomic_binary`` so ``.txt.gz`` / ``.fastq.gz`` members are decoded.
    """
    if _looks_like_zip(source_path):
        with zipfile.ZipFile(source_path) as archive:
            with archive.open(member_name) as raw:
                yield raw  # type: ignore[misc]
        return
    if _looks_like_tar(source_path):
        with tarfile.open(source_path) as archive:
            extracted = archive.extractfile(member_name)
            if extracted is None:
                raise ValueError(f"tar member is not a regular file: {member_name} in {source_path}")
            with extracted:
                yield extracted  # type: ignore[misc]
        return
    raise ValueError(f"source is not an archive: {source_path}")


def _open_bare_compressed(path: Path, compression: str | None) -> BinaryIO:
    if compression == "gzip":
        try:
            from isal import igzip as _igzip

            return _igzip.open(path, "rb")  # type: ignore[return-value]
        except ImportError:
            return gzip.open(path, "rb")  # type: ignore[return-value]
    if compression == "bzip2":
        return bz2.open(path, "rb")  # type: ignore[return-value]
    if compression == "xz":
        return lzma.open(path, "rb")  # type: ignore[return-value]
    return path.open("rb")


@contextmanager
def open_genomic_binary(
    source_path: Path, *, member_name: str | None = None, allow_archive: bool = True,
) -> Iterator[BinaryIO]:
    """Yield a decompressed binary stream over the genomic payload of ``source_path``.

    Peels, by content: zip / tar archives (selecting or honoring ``member_name``)
    and gzip / bzip2 / xz single-file compression. A bare, uncompressed file is
    streamed as-is. This is the single door through which both detection and the
    parsers reach raw bytes, so neither has to know how the file was packaged.
    """
    if _looks_like_zip(source_path):
        if not allow_archive:
            raise ValueError("Supply one file, not a ZIP archive.")
        with zipfile.ZipFile(source_path) as archive:
            member = member_name or _select_member(
                source_path, [i.filename for i in archive.infolist() if not i.is_dir()]
            )
            if member is None:
                raise ValueError(f"zip archive has no genomic member: {source_path}")
            with archive.open(member) as raw:
                yield _wrap_member_compression(raw, member)  # type: ignore[arg-type]
        return
    if _looks_like_tar(source_path):
        if not allow_archive:
            raise ValueError("Supply one file, not a tar archive.")
        with tarfile.open(source_path) as archive:
            member = member_name or _select_member(
                source_path, [m.name for m in archive.getmembers() if m.isfile()]
            )
            if member is None:
                raise ValueError(f"tar archive has no genomic member: {source_path}")
            extracted = archive.extractfile(member)
            if extracted is None:
                raise ValueError(f"tar member is not a regular file: {member} in {source_path}")
            yield _wrap_member_compression(extracted, member)  # type: ignore[arg-type]
        return
    stream = _open_bare_compressed(source_path, _compression_of(_read_head(source_path)))
    try:
        yield stream
    finally:
        stream.close()


@contextmanager
def _open_text_source(source_path: Path, *, member_name: str | None = None) -> Iterator[TextIO]:
    """Yield a decoded text stream over the genomic payload (see ``open_genomic_binary``)."""
    with open_genomic_binary(source_path, member_name=member_name) as binary:
        text = io.TextIOWrapper(binary, encoding="utf-8", errors="replace", newline="")
        try:
            yield text
        finally:
            # Detach so the wrapper's own close does not re-close the stream the
            # binary context manager already owns.
            text.detach()


def _clean_array_chrom(value: str) -> str:
    chrom = value.strip()
    if chrom in {"MT", "M"}:
        return "MT"
    if chrom.lower().startswith("chr"):
        chrom = chrom[3:]
    return chrom.upper() if chrom.upper() in {"X", "Y", "MT"} else chrom
