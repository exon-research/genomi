"""Bounded, single-pass exact sequence lookup on two explicitly supplied FASTQs."""
from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import os

from isal import igzip

from .alignment_reference import local_file

try:
    from . import _read_seeds as engine
except ImportError:
    from . import _portable_seeds as engine

WIDTH = 21
_CHUNK = 4 << 20
_RECORD_LIMIT = 16 << 20
_COMPLEMENT = bytes.maketrans(b"ACGT", b"TGCA")


def reverse(seq):
    return seq.translate(_COMPLEMENT)[::-1]


def unique_flanks(fasta, flanks):
    keys = sorted(flanks | {reverse(k) for k in flanks})
    if not keys:
        return set()
    index = engine.compile(keys)
    for name, length in zip(fasta.references, fasta.lengths, strict=True):
        for start in range(0, length - WIDTH + 1, _CHUNK):
            segment = fasta.fetch(name, start, min(length, start + _CHUNK + WIDTH - 1))
            engine.census(index, segment.encode("ascii"))
    occurrences = dict(zip(keys, engine.counts(index), strict=True))
    return {key for key in flanks if occurrences[key] == 1 and not occurrences[reverse(key)]}


def file_key(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def local_pair(paths):
    if (not isinstance(paths, (tuple, list)) or len(paths) != 2
            or not all(isinstance(p, str) and p.strip() for p in paths)):
        raise ValueError("invalid_fastq_pair")
    left, right = (local_file(Path(p).expanduser()) for p in paths)
    if left.samefile(right):
        raise ValueError("duplicate_fastq_mate")
    return left, right


def _open(stack, path, expected):
    handle = stack.enter_context(path.open("rb"))
    if file_key(os.fstat(handle.fileno())) != expected:
        raise ValueError("fastq_changed")
    if handle.peek(2).startswith(b"\x1f\x8b"):
        return stack.enter_context(igzip.open(handle, "rb"))
    return handle


def stream(paths, seeds, consume):
    """Both mates advance together. Never emit a partial result on malformed input."""
    keys = [file_key(p.stat()) for p in paths]
    index = engine.compile(sorted(seeds | {reverse(s) for s in seeds}))
    total = 0
    with ExitStack() as stack:
        files = [_open(stack, p, key) for p, key in zip(paths, keys, strict=True)]
        data, end = [b"", b""], [False, False]
        extend = False
        while True:
            for i in (0, 1):
                if not end[i] and (len(data[i]) < _CHUNK or extend):
                    extra = files[i].read(_CHUNK)
                    end[i] = not extra
                    data[i] += extra
            if not any(data) and all(end):
                break
            a, b, count, hits = engine.pairs(index, *data, *end)
            extend = count == 0
            if extend and (all(end) or max(map(len, data)) > _RECORD_LIMIT or any(
                    end[i] and not data[i] for i in (0, 1))):
                raise ValueError("invalid_fastq_pair")
            data = [data[0][a:], data[1][b:]]
            total += count
            for pair in hits:
                consume(pair)
    if not total:
        raise ValueError("empty_fastq_pair")
    if [file_key(p.stat()) for p in paths] != keys:
        raise ValueError("fastq_changed")
    return total
