"""Validate alignment dictionaries before decoding any reference-dependent reads."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import Any

import pysam

from ..runtime.external import file_metadata, matching_manifest, write_manifest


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


def decode_cram(path: Path, reference: Path, work: Path, *, force: bool = False) -> Path:
    """Only decode against a complete, verified local reference, never an inferred URI."""
    path = local_file(path)
    header = alignment_header(path, cram=True)
    sample_name(header)
    reference = checked_reference(reference, header, cram=True)
    work.mkdir(parents=True, exist_ok=True)
    bam = work / "decoded.bam"
    manifest = work / "decoded.bam.genomi-manifest.json"
    inputs = {"cram": file_metadata(path), "reference_fasta": file_metadata(reference)}
    if not force and bam.is_file() and matching_manifest(manifest, {**inputs, "bam": file_metadata(bam)}):
        return bam
    try:
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            pending = Path(tmp) / "decoded.bam"
            # -T binds the full verified FASTA before any record is decoded.
            pysam.view("-b", "-T", str(reference), "-o", str(pending), str(path), catch_stdout=False)
            pysam.quickcheck(str(pending))
            pending.replace(bam)
            write_manifest(manifest, {**inputs, "bam": file_metadata(bam)})
    except (OSError, pysam.SamtoolsError):
        raise ValueError("Cannot decode CRAM against the verified local reference.") from None
    return bam
