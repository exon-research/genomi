"""Local aligned-read evidence for multi-file intake."""

from __future__ import annotations

import re
from itertools import zip_longest
from pathlib import Path
from typing import Any

import pysam

from ..alignment import (
    align_fastq_to_bam,
    infer_genome_build_from_bam_header,
    normalize_alignment_genome_build,
)
from ..alignment_depth import iter_depth_tiles as iter_depth_tiles
from ..alignment_reference import alignment_header, checked_reference, decode_cram, local_file, sample_name
from .detection import detect_source
from .reference import installed_reference_fasta
from .sequencing import _materialize_bam_intake_if_needed, _resolve_fastq_pair


class AlignmentDependencyError(ValueError):
    def __init__(self, result: dict[str, Any]):
        self.result = result
        super().__init__("Alignment requires a missing local dependency.")


def _read_id(read: pysam.FastxRecord, mate: str) -> str:
    name = read.name
    if not name or not read.sequence or not read.quality or len(read.sequence) != len(read.quality):
        raise ValueError("Malformed FASTQ read or missing quality string.")
    if name.endswith(("/1", "/2")):
        if name[-1] != mate:
            raise ValueError("FASTQ mates have reversed read labels.")
        name = name[:-2]
    label = re.match(r"^([12]):", read.comment or "")
    if label and label[1] != mate:
        raise ValueError("FASTQ mate label disagrees with file order.")
    return name


def validate_fastq_pair(path: Path, mate: Path) -> dict[str, tuple[str, str]]:
    """Check every paired identifier, including legacy /1 and /2 and CASAVA labels."""
    path, mate = local_file(path), local_file(mate)
    if path.samefile(mate):
        raise ValueError("FASTQ mates must be distinct files.")
    count = 0
    probes = {}
    try:
        with pysam.FastxFile(str(path)) as left, pysam.FastxFile(str(mate)) as right:
            for first, second in zip_longest(left, right):
                if first is None or second is None:
                    raise ValueError("FASTQ mates have different read counts.")
                name = _read_id(first, "1")
                if name != _read_id(second, "2"):
                    raise ValueError("FASTQ mate identifiers disagree.")
                if count < 512:
                    probes[name] = first.sequence.upper(), second.sequence.upper()
                count += 1
    except (OSError, ValueError, UnicodeError):
        raise ValueError("Invalid FASTQ pair. Check read IDs, mate order, counts and quality strings.") from None
    if not count:
        raise ValueError("FASTQ files contain no reads.")

    return probes


def verify_read_origin(probes: dict[str, tuple[str, str]], alignments: list[Path]) -> None:
    """Only mark FASTQ as redundant if a supplied alignment contains the same read pairs."""
    for path in alignments:
        seen = set()
        with pysam.AlignmentFile(str(local_file(path)), "rb") as stream:
            for read in stream:
                if read.is_secondary or read.is_supplementary or not read.is_paired:
                    continue
                name = read.query_name
                if name not in probes or not read.query_sequence:
                    continue
                mate = int(read.is_read2)
                if read.get_forward_sequence().upper() != probes[name][mate]:
                    raise ValueError("aligned_read_sequence_mismatch")
                seen.add((name, mate))
                if len(seen) == 2 * len(probes):
                    return
    raise ValueError("aligned_read_origin_unverified")


def prepare_alignment(
    path: Path,
    *,
    reference_fasta: Path | None,
    mate: Path | None,
    work: Path,
    genome_build: str,
) -> tuple[Path, Path, str | None]:
    """Use a supplied alignment directly, or materialize a sorted BAM from paired reads."""
    path = local_file(path)
    detection = detect_source(path)
    fmt = detection.source_format
    work.mkdir(parents=True, exist_ok=True)
    inferred = None
    if fmt in {"bam", "cram"}:
        if mate is not None:
            raise ValueError("Only paired FASTQ inputs accept a mate.")
        path = _materialize_bam_intake_if_needed(path, detection=detection, work_dir=work, force=True)
        header = alignment_header(path, cram=fmt == "cram")
        inferred = infer_genome_build_from_bam_header(str(pysam.AlignmentHeader.from_dict(header)))
    elif fmt == "fastq":
        if mate is None:
            path, mate = _resolve_fastq_pair(path, detection=detection, work_dir=work, force=True)
        elif detection.member_name is not None:
            raise ValueError("A paired FASTQ archive already includes both mates.")
        validate_fastq_pair(path, mate)
    else:
        raise ValueError("Expected BAM, CRAM or paired FASTQ.")
    build = normalize_alignment_genome_build(genome_build, inferred)
    if inferred and build != inferred:
        raise ValueError("Alignment build disagrees with the requested genome build.")
    if reference_fasta is None:
        dependency = installed_reference_fasta(build)
        if dependency["status"] != "installed":
            raise AlignmentDependencyError(dependency)
        reference_fasta = Path(dependency["reference_fasta"])
    reference = local_file(reference_fasta)
    if fmt == "cram":
        return decode_cram(path, reference, work), reference, sample_name(header)
    if fmt == "fastq":
        assert mate is not None
        bam = work / "aligned.bam"
        result = align_fastq_to_bam(path, mate, reference, bam)
        if result["status"] == "requires_library_install":
            raise AlignmentDependencyError(result)
        path = bam
        header = alignment_header(path, cram=False)
    checked_reference(reference, header, cram=False)
    return path, reference, sample_name(header)
