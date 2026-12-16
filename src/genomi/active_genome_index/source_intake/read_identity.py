"""Order-independent comparison of read content. Never persist names or read strings."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from hashlib import sha256, sha512
from itertools import zip_longest
from pathlib import Path
import re
import sqlite3
import tempfile

import pysam

from ..alignment_reference import local_file, open_alignment
from ..import_space import check_workspace

_PHRED_ASCII = re.compile(rb"[!-~]+")
_SMALL = 65536
_MASK = (1 << 512) - 1


@dataclass(repr=False)
class Reads:
    count: int = 0
    total: int = 0
    retained: Counter | None = field(default_factory=Counter)

    def add(self, key):
        self.count += 1
        # A commutative checksum with multiplicity: coordinate sorting changes
        # order. Neither duplicate names nor repeated reads cancel in pairs.
        self.total = (self.total + int.from_bytes(sha512(key).digest(), "big")) & _MASK
        if self.count > _SMALL:
            self.retained = None
        if self.retained is not None:
            self.retained[key] += 1

    def signature(self):
        return {"count": self.count, "digest": f"{self.total:0128x}"}


def _key(name, mate, bases, quality):
    if name.endswith(("/1", "/2")):
        if name[-1] != mate:
            raise ValueError("invalid_read_mate")
        name = name[:-2]
    if not name or not bases or quality is None or len(quality) != len(bases):
        raise ValueError("missing_read_content")
    if not _PHRED_ASCII.fullmatch(quality):
        raise ValueError("invalid_read_quality")
    return name, sha256(b"\0".join((name.encode(), mate.encode(), bases.upper().encode(), quality))).digest()


def _pairs(path: Path, mate: Path):
    path, mate = local_file(path), local_file(mate)
    if path.samefile(mate):
        raise ValueError("FASTQ mates must be distinct files.")
    try:
        with pysam.FastxFile(str(path)) as left, pysam.FastxFile(str(mate)) as right:
            for first, second in zip_longest(left, right):
                if first is None or second is None:
                    raise ValueError("inconsistent_read_counts")
                pair = []
                for read, direction in ((first, "1"), (second, "2")):
                    label = re.match(r"^([12]):", read.comment or "")
                    if not read.quality or not read.name or (label and label[1] != direction):
                        raise ValueError("invalid_read_mate")
                    pair.append(_key(read.name, direction, read.sequence, read.quality.encode("ascii")))
                if pair[0][0] != pair[1][0]:
                    raise ValueError("mismatched_mate_identifiers")
                yield pair[0][1]
                yield pair[1][1]
    except (OSError, ValueError, UnicodeError):
        raise ValueError("Invalid FASTQ pair. Check read IDs, mate order, counts and quality strings.") from None


def validate_fastq_pair(path: Path, mate: Path) -> Reads:
    reads = Reads()
    for key in _pairs(path, mate):
        reads.add(key)
    if not reads.count:
        raise ValueError("FASTQ files contain no reads.")
    return reads


def _aligned(path, reference, alignment=None):
    with open_alignment(path, reference) as stream:
        for read in stream:
            if alignment is not None:
                # Only share an analytical depth track after checking all
                # inputs to the fragment-depth algorithm in coordinate order.
                fields = (read.query_name, read.flag, read.reference_name, read.reference_start,
                          read.mapping_quality, read.cigarstring, read.next_reference_name,
                          read.next_reference_start, read.template_length, read.query_sequence, read.qual,
                          read.get_tag("RG") if read.has_tag("RG") else None)
                alignment.update(repr(fields).encode() + b"\n")
            if read.is_secondary or read.is_supplementary:
                continue
            if not read.is_paired or read.is_read1 == read.is_read2:
                yield None
                continue
            # pysam exposes SAM ASCII qualities in alignment order. Reverse
            # once in C, avoiding two Python loops over each base in a WGS.
            quality = read.qual
            name = read.query_name
            if not name or not read.query_sequence or quality is None:
                yield None
                continue
            forward = quality[::-1] if read.is_reverse else quality
            yield _key(name, "2" if read.is_read2 else "1", read.get_forward_sequence(),
                       forward.encode("ascii"))[1]


def alignment_signature(path, reference=None):
    reads = Reads()
    incomplete = 0
    alignment = sha256()
    for key in _aligned(path, reference, alignment):
        if key is None:
            incomplete += 1
        else:
            reads.add(key)
    signature = {**reads.signature(), "alignment": alignment.hexdigest(), "other_primary_count": incomplete}
    return signature


def same_reads(a, b):
    return (a.get("count") and a.get("count") == b.get("count") and a.get("digest") == b.get("digest")
            and not a.get("other_primary_count") and not b.get("other_primary_count"))


def checked_signature(path, reference, expected):
    """A syntactically complete CRAM can still contain a valid prefix only."""
    signature = alignment_signature(path, reference)
    if expected and not same_reads(expected, signature):
        raise ValueError("aligned_read_content_mismatch")
    return signature


def _contained(pair, reads, path, reference, folder):
    if reads.retained is not None:
        remaining = reads.retained.copy()
        for key in _aligned(path, reference):
            if remaining.get(key):
                remaining[key] -= 1
                if not remaining[key]:
                    del remaining[key]
        return not remaining
    # The usual full-delivery comparison needs only constant space. For a
    # strictly smaller lane, prove containment with a private disk counter.
    with tempfile.TemporaryDirectory(dir=folder) as tmp, closing(sqlite3.connect(Path(tmp) / "counts.db")) as db:
        check_workspace(db)
        db.execute("pragma journal_mode=off")
        db.execute("pragma synchronous=off")
        db.execute("pragma cache_size=-32768")
        db.execute("create table remaining(key blob primary key,n integer) without rowid")
        db.executemany("insert into remaining values (?,1) on conflict(key) do update set n=n+1",
                       ((key,) for key in _pairs(*pair)))
        db.executemany("update remaining set n=n-1 where key=? and n>0", ((k,) for k in _aligned(path, reference) if k))
        db.commit()
        check_workspace()
        return db.execute("select 1 from remaining where n>0 limit 1").fetchone() is None


def verify_read_origin(pair, reads, parts, folder):
    for part in parts:
        if not part.alignment:
            continue
        signature = part.member.read_signature
        equal = same_reads(reads.signature(), signature)
        if equal or (reads.count <= signature["count"] and _contained(pair, reads, part.alignment, part.reference, folder)):
            return {"relationship": "same_reads" if equal else "verified_subset", "member": part.member.ordinal,
                    "compared_read_count": reads.count}
    raise ValueError("aligned_read_sequence_mismatch")
