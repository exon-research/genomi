"""Inspect one local archived alignment without retaining a reconstructed alignment."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from itertools import chain
import os
from pathlib import Path
import tempfile
import zlib

import pysam

from ..coordinates import chromosome_aliases
from . import archive
from .alignment_reference import checked_reference, local_file
from .source_intake.detection import detect_source
from .source_intake.sequencing import _materialize_bam_intake_if_needed
from .vcf import parse_region


def _plain(chunk, fmt):
    if fmt == "cram":
        return chunk.startswith(b"CRAM")
    try:
        return zlib.decompressobj(31).decompress(chunk, 4) == b"BAM\1"
    except zlib.error:
        return False


def _feed(fd, chunks):
    with os.fdopen(fd, "wb") as sink:
        for chunk in chunks:
            sink.write(chunk)


@contextmanager
def _input(key, digest, fmt):
    chunks = archive.iter_bytes(key, digest)
    head = next(chunks, None)
    if not head:
        raise ValueError("empty_alignment")
    if not _plain(head, fmt):
        # ZIP/TAR member selection needs a seekable private container.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = archive.restore(key, root / "input", digests=[digest])[digest]
            detection = detect_source(source)
            if detection.source_format != fmt:
                raise ValueError("alignment_format_mismatch")
            path = _materialize_bam_intake_if_needed(source, detection=detection, work_dir=root, force=True)
            yield str(local_file(path)), "temporary_container"
        return

    # Both BAM and CRAM readers can consume a non-seekable file descriptor.
    # Drain the stream even after htslib finds its EOF block: the content hash
    # is only final after the last archived byte has been consumed.
    read_fd, write_fd = os.pipe()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(_feed, write_fd, chain((head,), chunks))
        with os.fdopen(read_fd, "rb", buffering=0) as stream:
            yield stream, "sequential_stream"
            while stream.read(1024 * 1024):
                pass
        pending.result()


def _scan(stream, region, limit):
    chrom, left, right = region
    matches = set(chromosome_aliases(chrom)).intersection(stream.references)
    if len(matches) != 1:
        raise ValueError("alignment_contig_missing_or_ambiguous")
    contig = matches.pop()
    if right > stream.get_reference_length(contig):
        raise ValueError("region_outside_alignment_contig")
    matched = 0
    rows = []
    bases = {}
    for read in stream:
        if read.is_unmapped or read.is_secondary or read.is_supplementary or read.reference_name != contig:
            continue
        start, end = read.reference_start + 1, read.reference_end
        if end is None or start > right or end < left:
            continue
        matched += 1
        if len(rows) < limit:
            rows.append({"start": start, "end": end, "reverse": read.is_reverse, "mapping_quality": read.mapping_quality,
                         "duplicate": read.is_duplicate, "qc_failed": read.is_qcfail})
        seq = read.query_sequence
        if not seq:
            continue
        q = 0
        pos = start
        for op, size in read.cigartuples or ():
            if pos > right:
                break
            if op in (0, 7, 8):
                for at in range(max(left, pos), min(right + 1, pos + size)):
                    base = seq[q + at - pos].upper()
                    bases.setdefault(at, Counter())[base if base in "ACGT" else "N"] += 1
            if op in (0, 1, 4, 7, 8):
                q += size
            if op in (0, 2, 3, 7, 8):
                pos += size
    return {"chrom": contig, "start": left, "end": right, "overlapping_primary_reads": matched,
            "observations": rows, "truncated": matched > len(rows),
            "base_counts": [{"pos": i, **counts} for i, counts in sorted(bases.items())],
            "count_scope": "primary_alignments_including_duplicates_and_qc_failures"}


def inspect(key, digest, fmt, region, limit, reference):
    if fmt not in {"bam", "cram"}:
        raise ValueError("alignment_member_required")
    if fmt == "cram" and not reference:
        raise ValueError("local_reference_required")
    try:
        interval = parse_region(region)
    except (ValueError, TypeError):
        raise ValueError("invalid_alignment_interval") from None
    if interval[2] - interval[1] >= 1000 or not 1 <= limit <= 500:
        raise ValueError("invalid_alignment_interval")
    reference = local_file(reference) if reference else None
    options = {"reference_filename": str(reference)} if reference else {}
    with _input(key, digest, fmt) as (handle, access):
        with pysam.AlignmentFile(handle, "rc" if fmt == "cram" else "rb", **options) as stream:
            if not (stream.is_cram if fmt == "cram" else stream.is_bam):
                raise ValueError("alignment_format_mismatch")
            if reference:
                checked_reference(reference, stream.header.to_dict(), cram=fmt == "cram")
            data = _scan(stream, interval, limit)
    return {"status": "completed", "format": fmt, "access": access, "original_bytes": "verified", **data}
