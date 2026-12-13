from __future__ import annotations

from pathlib import Path

from ...runtime.paths import expand_user_path
from .agi_store import JsonObject
from .arrays import (
    parse_consumer_array_source,
    SUPPORTED_CONSUMER_ARRAY_FORMATS,
)
from .detection import SourceDetection, detect_source
from .genome_bundle import parse_genome_bundle_source
from .sequencing import parse_bam_source, parse_fastq_source
from .vcf import _parse_vcf_active_genome_index


SUPPORTED_VARIANT_CALLSET_FORMATS = frozenset({"vcf", "gvcf"})
SUPPORTED_SEQUENCING_SOURCE_FORMATS = frozenset({"bam", "fastq"})
SUPPORTED_GENOME_BUNDLE_FORMATS = frozenset({"genome"})
SUPPORTED_SOURCE_FORMATS = (
    SUPPORTED_VARIANT_CALLSET_FORMATS
    | SUPPORTED_SEQUENCING_SOURCE_FORMATS
    | SUPPORTED_CONSUMER_ARRAY_FORMATS
    | SUPPORTED_GENOME_BUNDLE_FORMATS
)


def parse_source(
    source: str | Path,
    *,
    evidence_db: str | Path | None = None,
    source_evidence_db: str | Path | None = None,
    shared_evidence_db: str | Path | None = None,
    reference_fasta: str | Path | None = None,
    auto_reference_fasta: bool = True,
    genome_build: str = "auto",
    force: bool = False,
    max_records: int | None = None,
    parallel_workers: int | None = None,
    managed_detection: SourceDetection | None = None,
) -> JsonObject:
    source_path = expand_user_path(source)
    detection = managed_detection or detect_source(source_path)
    if detection.source_format in SUPPORTED_VARIANT_CALLSET_FORMATS:
        result = _parse_vcf_active_genome_index(
            source_path,
            managed=managed_detection is not None,
            detection=detection,
            evidence_db=evidence_db,
            source_evidence_db=source_evidence_db,
            shared_evidence_db=shared_evidence_db,
            reference_fasta=reference_fasta,
            auto_reference_fasta=auto_reference_fasta,
            genome_build=genome_build,
            force=force,
            max_records=max_records,
            parallel_workers=parallel_workers,
        )
        result["source_format"] = detection.source_format
        result["source_kind"] = detection.source_kind
        result["source"] = str(source_path)
        return result
    if detection.source_format == "bam":
        return parse_bam_source(
            source_path,
            detection=detection,
            evidence_db=evidence_db,
            source_evidence_db=source_evidence_db,
            shared_evidence_db=shared_evidence_db,
            reference_fasta=reference_fasta,
            auto_reference_fasta=auto_reference_fasta,
            genome_build=genome_build,
            force=force,
            max_records=max_records,
            parallel_workers=parallel_workers,
        )
    if detection.source_format in SUPPORTED_CONSUMER_ARRAY_FORMATS:
        return parse_consumer_array_source(
            source_path,
            detection=detection,
            evidence_db=evidence_db,
            source_evidence_db=source_evidence_db,
            shared_evidence_db=shared_evidence_db,
            genome_build=genome_build,
            force=force,
            max_records=max_records,
        )
    if detection.source_format in SUPPORTED_GENOME_BUNDLE_FORMATS:
        return parse_genome_bundle_source(
            source_path,
            detection=detection,
            evidence_db=evidence_db,
            source_evidence_db=source_evidence_db,
            shared_evidence_db=shared_evidence_db,
            genome_build=genome_build,
            force=force,
            max_records=max_records,
        )
    if detection.source_format == "fastq":
        return parse_fastq_source(
            source_path,
            detection=detection,
            evidence_db=evidence_db,
            source_evidence_db=source_evidence_db,
            shared_evidence_db=shared_evidence_db,
            reference_fasta=reference_fasta,
            auto_reference_fasta=auto_reference_fasta,
            genome_build=genome_build,
            force=force,
            max_records=max_records,
            parallel_workers=parallel_workers,
        )
    raise ValueError(f"unsupported source format: {detection.source_format}")
