"""Local aligned-read evidence for multi-file intake."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pysam

from ..alignment import (
    align_fastq_to_bam,
    infer_genome_build_from_bam_header,
    normalize_alignment_genome_build,
)
from ..alignment_depth import iter_depth_tiles as iter_depth_tiles
from ..alignment_reference import alignment_header, checked_reference, is_cram, local_file, sample_name
from .detection import detect_source
from .read_identity import validate_fastq_pair as validate_fastq_pair
from .reference import installed_reference_fasta
from .sequencing import _materialize_bam_intake_if_needed, _resolve_fastq_pair


class AlignmentDependencyError(ValueError):
    def __init__(self, result: dict[str, Any]):
        self.result = result
        super().__init__("Alignment requires a missing local dependency.")


def prepare_alignment(
    path: Path,
    *,
    reference_fasta: Path | None,
    mate: Path | None,
    work: Path,
    genome_build: str,
    evidence=(),
    expected_reads: dict | None = None,
) -> tuple[Path, Path, str | None]:
    """Use a supplied alignment directly, or materialize a sorted alignment from paired reads."""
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
        if reference_fasta and evidence:
            from .fastq_preflight import preflight_fastq
            preflight_fastq(path, mate, reference_fasta, evidence)
        reads = validate_fastq_pair(path, mate)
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
    if fmt == "fastq":
        assert mate is not None
        bam = work / "aligned.bam"
        result = align_fastq_to_bam(path, mate, reference, bam)
        if result["status"] == "requires_library_install":
            raise AlignmentDependencyError(result)
        path = local_file(Path(result["output"]))
        if expected_reads is not None and is_cram(path):
            expected_reads.update(reads.signature())
        header = alignment_header(path, cram=is_cram(path))
    checked_reference(reference, header, cram=is_cram(path))
    return path, reference, sample_name(header)
