from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from ...runtime.paths import expand_user_path
from .._agi_schema import _active_genome_index_build_lock, default_agi_path
from .agi_store import JsonObject
from .arrays import (
    parse_consumer_array_source,
    SUPPORTED_CONSUMER_ARRAY_FORMATS,
)
from .detection import detect_source
from .genome_bundle import parse_genome_bundle_source
from .published import vcf_publication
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
    limit_workspace_to_input: bool = False,
) -> JsonObject:
    if isinstance(source, dict):
        from .multi import parse_multi
        return parse_multi(
            source, evidence_db=evidence_db, source_evidence_db=source_evidence_db,
            shared_evidence_db=shared_evidence_db, reference_fasta=reference_fasta,
            auto_reference_fasta=auto_reference_fasta, genome_build=genome_build, force=force,
            max_records=max_records, parallel_workers=parallel_workers, publication_scope=publication_scope,
            limit_workspace_to_input=limit_workspace_to_input,
        )
    source_path = expand_user_path(source)
    detection = detect_source(source_path)
    if publication_scope is not None:
        from .originals import hold_originals
        from ..alignment import paired_fastq_r2_name

        paths = [source_path]
        if detection.source_format == "fastq" and detection.member_name is None:
            if mate := paired_fastq_r2_name(source_path.name):
                paths.append(source_path.with_name(mate))
        publication_scope.enter_context(hold_originals(paths))
        if not source_path.exists():
            raise ValueError("original_unavailable")
        from ..import_space import ImportSpace, input_size
        from ...runtime.paths import run_work_dir_for_source

        work = run_work_dir_for_source(source_path, source_format=detection.source_format)
        work.mkdir(parents=True, exist_ok=True, mode=0o700)
        size = input_size(paths)
        sequencing = detection.source_format in SUPPORTED_SEQUENCING_SOURCE_FORMATS
        publication_scope.enter_context(ImportSpace(
            work, size, cap=limit_workspace_to_input or (sequencing and size >= 64 << 20),
        ))
    if detection.source_format in SUPPORTED_VARIANT_CALLSET_FORMATS:
        # Hold the same content-specific lock through publication and
        # registration. Direct callers retain their own mutable database.
        managed = publication_scope is not None
        if managed:
            build = default_agi_path(source_path)
            publication_scope.enter_context(vcf_publication(build))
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
    # Standalone archives can expand to much more than their on-disk size.
    # Limit extracted members to this publication, even if the caller aborts.
    archive_workspace = None
    if publication_scope is not None:
        publication_scope.enter_context(_active_genome_index_build_lock(work / "source.intake"))
    if publication_scope is not None and detection.source_format in SUPPORTED_SEQUENCING_SOURCE_FORMATS:
        archive_workspace = Path(publication_scope.enter_context(TemporaryDirectory(dir=work)))
    if detection.source_format in {"bam", "cram"}:
        return parse_bam_source(
            source_path,
            archive_workspace=archive_workspace,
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
            managed=publication_scope is not None,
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
            managed=publication_scope is not None,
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
            archive_workspace=archive_workspace,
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
