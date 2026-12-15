from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path

from ...runtime.paths import expand_user_path
from .._agi_schema import _active_genome_index_build_lock, default_agi_path
from .agi_store import JsonObject
from .arrays import (
    parse_consumer_array_source,
    SUPPORTED_CONSUMER_ARRAY_FORMATS,
)
from .detection import detect_source
from .genome_bundle import parse_genome_bundle_source
from .sequencing import parse_bam_source, parse_fastq_source
from .vcf import _parse_vcf_active_genome_index


SUPPORTED_VARIANT_CALLSET_FORMATS = frozenset({"vcf", "gvcf"})
SUPPORTED_SEQUENCING_SOURCE_FORMATS = frozenset({"bam", "cram", "fastq"})
SUPPORTED_GENOME_BUNDLE_FORMATS = frozenset({"genome"})
SUPPORTED_SOURCE_FORMATS = (
    SUPPORTED_VARIANT_CALLSET_FORMATS
    | SUPPORTED_SEQUENCING_SOURCE_FORMATS
    | SUPPORTED_CONSUMER_ARRAY_FORMATS
    | SUPPORTED_GENOME_BUNDLE_FORMATS
)


def parse_source(
    source: str | Path | dict,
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
    publication_scope: ExitStack | None = None,
) -> JsonObject:
    if isinstance(source, dict):
        from .multi import parse_multi
        return parse_multi(
            source, evidence_db=evidence_db, source_evidence_db=source_evidence_db,
            shared_evidence_db=shared_evidence_db, reference_fasta=reference_fasta,
            auto_reference_fasta=auto_reference_fasta, genome_build=genome_build, force=force,
            max_records=max_records, parallel_workers=parallel_workers, publication_scope=publication_scope,
        )
    source_path = expand_user_path(source)
    detection = detect_source(source_path)
    if detection.source_format in SUPPORTED_VARIANT_CALLSET_FORMATS:
        # Hold the same content-specific lock through publication and
        # registration. Direct callers retain their own mutable database.
        managed = publication_scope is not None and detection.source_format == "vcf"
        if managed:
            build = default_agi_path(source_path)
            publication_scope.enter_context(_active_genome_index_build_lock(build.with_suffix(".intake")))
        result = _parse_vcf_active_genome_index(
            source_path,
            managed=managed,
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
    if detection.source_format in {"bam", "cram"}:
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
