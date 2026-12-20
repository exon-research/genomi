"""Bounded, resumable reads of public AVI files and stored ZIP64 members."""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlsplit

from ..background_jobs import report_job_progress
from .registry import USER_AGENT

_BLOCK = 4 * 1024**2
_RESERVE = 4 * 1024**3
_RANGE = 64 * 1024**2
_WORKERS = 4


def _backoff(attempt: int) -> None:
    if attempt >= 10:
        raise OSError("AVI download interrupted. Repeat the same install to resume.") from None
    time.sleep(min(30, 2 ** (attempt - 1)))


def check_space(directory: Path, additional: int) -> None:
    free = shutil.disk_usage(directory).free
    required = max(0, additional) + _RESERVE
    if free < required:
        raise ValueError(f"Insufficient space for AVI: {free} bytes available, {required} required including reserve")


class RemoteFile(io.RawIOBase):
    """Seek via HTTPS ranges. Sequential reads share one connection up to 128 MiB."""

    def __init__(self, url: str, *, start: int = 0, stop: int | None = None):
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("Expected an HTTPS AVI download URL without embedded credentials")
        self.url = url
        self.pos = start
        self.stop = stop
        self.size = None
        self.response = None
        self.validator = None
        self.end = 0
        attempts = 0
        while self.response is None:
            try:
                self._request(65536 if stop is None else stop - start)
            except (OSError, HTTPException):
                attempts += 1
                _backoff(attempts)

    def _drop(self):
        if self.response is not None:
            self.response.close()
            self.response = None

    def close(self):
        self._drop()
        super().close()

    def tell(self):
        return self.pos

    def seekable(self):
        return True

    def readable(self):
        return True

    def seek(self, offset, whence=os.SEEK_SET):
        new = (0, self.pos, self.size)[whence] + offset
        if new < 0:
            raise OSError("Invalid AVI file offset")
        if new != self.pos:
            self._drop()
            self.pos = new
        return new

    def _request(self, count):
        self._drop()
        end = self.pos + count
        if self.size is not None:
            end = min(end, self.size)
        if self.stop is not None:
            end = min(end, self.stop)
        request = urllib.request.Request(
            self.url,
            headers={
                "Range": f"bytes={self.pos}-{end - 1}",
                "User-Agent": USER_AGENT,
                "Accept-Encoding": "identity",
            },
        )
        try:
            resp = urllib.request.urlopen(request, timeout=90)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (408, 429, 500, 502, 503, 504):
                raise OSError(f"Transient AVI HTTP {exc.code}") from None
            raise ValueError(f"AVI HTTP {exc.code}. Check source access or supply a local file.") from None
        self.response = resp
        try:
            if urlsplit(resp.geturl()).scheme != "https" or resp.headers.get_content_type() in (
                "text/html",
                "application/json",
            ):
                raise ValueError("AVI source requires sign-in or did not return data. Supply a local file.")
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp.headers.get("Content-Range", ""))
            if resp.status == 206 and match:
                start, last, size = map(int, match.groups())
                if start != self.pos or not start <= last < min(end, size):
                    raise ValueError("Incorrect AVI byte range")
                self.end = last + 1
            elif resp.status == 200 and self.pos == 0:
                size = self.end = int(resp.headers.get("Content-Length", "0"))
            else:
                raise ValueError("Source does not support the required byte range. Supply a local file.")
            validator = resp.headers.get("ETag") or resp.headers.get("Last-Modified")
            if size <= 0 or (self.size is not None and (size != self.size or validator != self.validator)):
                raise ValueError("Missing or changed AVI source size or validator")
            self.size = size
            self.validator = validator
        except Exception:
            self._drop()
            raise

    def read(self, size=-1):
        remaining = self.size - self.pos
        n = remaining if size < 0 else min(size, remaining)
        # zipfile reads the central directory before any payload.
        if n > 64 * 1024**2:
            raise ValueError("Unexpectedly large AVI ZIP directory")
        chunks = bytearray()
        attempts = 0
        while len(chunks) < n:
            try:
                if self.response is None or self.pos == self.end:
                    self._request(128 * 1024**2 if n >= _BLOCK else max(65536, n))
                part = self.response.read(min(n - len(chunks), self.end - self.pos))
                if not part:
                    raise EOFError
                self.pos += len(part)
                chunks.extend(part)
            except (OSError, HTTPException, EOFError):
                self._drop()
                attempts += 1
                _backoff(attempts)
        return bytes(chunks)


def _fetch_range(remote: RemoteFile, start: int, stop: int) -> bytes:
    with RemoteFile(remote.url, start=start, stop=stop) as part:
        if part.size != remote.size or part.validator != remote.validator:
            raise ValueError("AVI mirror changed during transfer")
        return part.read(stop - start)


def _chunks(stream: BinaryIO, remaining: int, *, pinned: bool):
    # Only parallelize a pinned, whole-file mirror. Commit contiguous bytes
    # in order so an interrupted transfer is always a resumable prefix.
    if pinned and remaining > _RANGE and isinstance(stream, RemoteFile):
        start = stream.tell()
        stop = start + remaining
        stream._drop()
        pending = deque()
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            for pos in range(start, stop, _RANGE):
                pending.append(pool.submit(_fetch_range, stream, pos, min(stop, pos + _RANGE)))
                if len(pending) == _WORKERS:
                    yield pending.popleft().result()
            while pending:
                yield pending.popleft().result()
        stream.seek(stop)
    else:
        while remaining:
            chunk = stream.read(min(_BLOCK, remaining))
            if not chunk:
                raise EOFError("Incomplete AVI download")
            yield chunk
            remaining -= len(chunk)


def transfer(
    stream: BinaryIO,
    dest: Path,
    size: int,
    *,
    checksum: str | None = None,
    crc: int | None = None,
    resume: bool = False,
) -> str:
    """Only reuse prefixes when an expected checksum binds them to the source."""
    offset = dest.stat().st_size if resume and dest.exists() and (crc is not None or checksum) else 0
    if offset > size:
        offset = 0
    check_space(dest.parent, size - offset)
    digest = hashlib.sha256()
    actual_crc = 0
    if offset:
        report_job_progress({"phase": "checking_avi_prefix", "bytes_completed": offset, "total_bytes": size})
        with dest.open("rb") as previous:
            for chunk in iter(lambda: previous.read(_BLOCK), b""):
                digest.update(chunk)
                if crc is not None:
                    actual_crc = zlib.crc32(chunk, actual_crc)
        stream.seek(offset, os.SEEK_CUR)
    with dest.open("ab" if offset else "wb") as out:
        remaining = size - offset
        until_check = 0
        for chunk in _chunks(stream, remaining, pinned=bool(checksum)):
            if until_check <= 0:
                check_space(dest.parent, remaining)
                report_job_progress(
                    {"phase": "downloading_avi", "bytes_completed": size - remaining, "total_bytes": size}
                )
                until_check = 256 * 1024**2
            out.write(chunk)
            digest.update(chunk)
            if crc is not None:
                actual_crc = zlib.crc32(chunk, actual_crc)
            remaining -= len(chunk)
            until_check -= len(chunk)
    if (crc is not None and crc != actual_crc) or (checksum and checksum != digest.hexdigest()):
        dest.unlink()
        raise ValueError("AVI file checksum mismatch")
    return digest.hexdigest()


def extract_zip(stream: BinaryIO, dest: Path) -> str:
    """Extract only a unique score table and matching index. Never trust archive paths."""
    with zipfile.ZipFile(stream) as archive:
        candidates = [m for m in archive.infolist() if m.filename.lower().endswith((".tsv.gz", ".tsv.bgz", ".tsv"))]
        if len(candidates) != 1:
            raise ValueError("Expected one AVI TSV in ZIP")
        table = candidates[0]
        members = [table] + [
            m for m in archive.infolist() if m.filename in (table.filename + ".tbi", table.filename + ".csi")
        ]
        remaining = 0
        for member in members:
            path = Path(str(dest) + member.filename[len(table.filename) :])
            existing = path.stat().st_size if path.is_file() and member.compress_type == zipfile.ZIP_STORED else 0
            remaining += member.file_size - existing if existing <= member.file_size else member.file_size
        check_space(dest.parent, remaining)
        for member in members:
            target = Path(str(dest) + member.filename[len(table.filename) :])
            with archive.open(member) as reader:
                if member.compress_type == zipfile.ZIP_STORED:
                    # ZipFile.open validated and consumed the local header. Resume
                    # from a raw byte offset without replaying the entire member.
                    result = transfer(stream, target, member.file_size, crc=member.CRC, resume=True)
                else:
                    result = transfer(reader, target, member.file_size, crc=member.CRC)
                if member is table:
                    fingerprint = result
        return fingerprint
