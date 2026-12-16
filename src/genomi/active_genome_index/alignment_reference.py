"""Validate alignment dictionaries before decoding any reference-dependent reads."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pysam


def local_file(path: Path) -> Path:
    # Never hand htslib a URL, a stream ("-"), or a remote index specifier.
    if not path.is_file() or "##idx##" in str(path):
        raise ValueError("Expected a local regular file.")
    return path.resolve(strict=True)


def alignment_header(path: Path, *, cram: bool) -> dict[str, Any]:
    # Reading just the dictionary does not decode CRAM slices or seek @SQ URs.
    try:
        path = local_file(path)
        if cram:
            with path.open("rb") as fh:
                if fh.read(4) != b"CRAM":
                    raise ValueError
            text = pysam.view("-H", "--no-PG", str(path))
            return pysam.AlignmentHeader.from_text(text).to_dict()
        with pysam.AlignmentFile(str(path), "rb") as stream:
            if not stream.is_bam:
                raise ValueError
            return stream.header.to_dict()
    except (OSError, ValueError, TypeError, pysam.SamtoolsError):
        raise ValueError("Invalid local alignment header.") from None


def sample_name(header: dict[str, Any]) -> str | None:
    groups = header.get("RG", [])
    samples = {str(group.get("SM") or "").strip() for group in groups}
    if len(samples) > 1:
        raise ValueError("Expected a single sample across all alignment read groups.")
    return next(iter(samples), None) or None


def checked_reference(reference: Path, header: dict[str, Any], *, cram: bool) -> Path:
    """Check every contig against the local FASTA, including all supplied M5 digests."""
    reference = local_file(reference)
    index = Path(f"{reference}.fai")
    try:
        if not index.is_file() or index.stat().st_mtime_ns < reference.stat().st_mtime_ns:
            pysam.faidx(str(reference))
        with pysam.FastaFile(str(reference)) as fasta:
            lengths = dict(zip(fasta.references, fasta.lengths, strict=True))
            seen: set[str] = set()
            for contig in header.get("SQ", []):
                name = contig["SN"]
                length = contig["LN"]
                if name in seen or lengths.get(name) != length or length < 1:
                    raise ValueError("Alignment and local reference contigs or lengths disagree.")
                seen.add(name)
                digest = contig.get("M5")
                if cram and not digest:
                    raise ValueError("CRAM requires an M5 checksum for every reference sequence.")
                if digest:
                    checksum = hashlib.md5(usedforsecurity=False)
                    for start in range(0, length, 4_194_304):
                        bases = fasta.fetch(name, start, min(start + 4_194_304, length))
                        checksum.update(bases.upper().encode("ascii"))
                    if checksum.hexdigest() != digest.lower():
                        raise ValueError("Alignment M5 checksum disagrees with the local reference.")
            if not seen or not lengths:
                raise ValueError("Missing reference sequence dictionary.")
    except (OSError, KeyError, pysam.SamtoolsError):
        raise ValueError("Cannot read or index the local reference FASTA.") from None
    return reference


def is_cram(path: Path) -> bool:
    """A grouped, archived or restored alignment may not have a format suffix."""
    with local_file(path).open("rb") as stream:
        return stream.read(4) == b"CRAM"


def open_alignment(path: Path, reference: Path | None) -> pysam.AlignmentFile:
    """Stream the original file sequentially, without building a derivative or a sidecar."""
    path = local_file(path)
    if is_cram(path):
        if reference is None:
            raise ValueError("CRAM requires a verified local reference FASTA.")
        header = alignment_header(path, cram=True)
        sample_name(header)
        fasta = checked_reference(reference, header, cram=True)
        return pysam.AlignmentFile(str(path), "rc", reference_filename=str(fasta))
    stream = pysam.AlignmentFile(str(path), "rb")
    if not stream.is_bam:
        stream.close()
        raise ValueError("Expected a BAM or CRAM alignment.")
    return stream
