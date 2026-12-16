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
    fmt = detection.source_format
    common = dict(detection=detection, evidence_db=evidence_db, source_evidence_db=source_evidence_db,
                  shared_evidence_db=shared_evidence_db, genome_build=genome_build, force=force,
                  max_records=max_records)
    sequencing = dict(reference_fasta=reference_fasta, auto_reference_fasta=auto_reference_fasta,
                      parallel_workers=parallel_workers)
    managed = publication_scope is not None
    with ExitStack() as local:
        archive_workspace = None
        if managed or limit_workspace_to_input:
            stack = publication_scope if managed else local
            work = _single_workspace(stack, source_path, detection, limit_workspace_to_input)
            if fmt in SUPPORTED_SEQUENCING_SOURCE_FORMATS:
                archive_workspace = Path(stack.enter_context(TemporaryDirectory(dir=work)))
        if fmt in SUPPORTED_VARIANT_CALLSET_FORMATS:
            result = _parse_vcf_active_genome_index(source_path, managed=managed, **common, **sequencing)
            result.update(source_format=fmt, source_kind=detection.source_kind, source=str(source_path))
            return result
        if fmt in SUPPORTED_CONSUMER_ARRAY_FORMATS:
            return parse_consumer_array_source(source_path, managed=managed, **common)
        if fmt in SUPPORTED_GENOME_BUNDLE_FORMATS:
            return parse_genome_bundle_source(source_path, managed=managed, **common)
        if fmt in SUPPORTED_SEQUENCING_SOURCE_FORMATS:
            parse = parse_fastq_source if fmt == "fastq" else parse_bam_source
            return parse(source_path, archive_workspace=archive_workspace, **common, **sequencing)
        raise ValueError(f"unsupported source format: {fmt}")


def _single_workspace(stack, source_path, detection, limit_workspace_to_input):
    from ...runtime.paths import run_work_dir_for_source
    from ..alignment import paired_fastq_r2_name
    from .._agi_schema import AGI_PAGE_BYTES
    from ..import_space import ImportSpace, input_size, require_capacity
    from .originals import hold_originals

    fmt = detection.source_format
    paths = [source_path]
    if fmt == "fastq" and detection.member_name is None:
        if mate := paired_fastq_r2_name(source_path.name):
            paths.append(source_path.with_name(mate))
    stack.enter_context(hold_originals(paths))
    if not source_path.exists():
        raise ValueError("original_unavailable")
    work = run_work_dir_for_source(source_path, source_format=fmt)
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Take the baseline under the same lock that protects the publication.
    if fmt in SUPPORTED_VARIANT_CALLSET_FORMATS:
        stack.enter_context(vcf_publication(default_agi_path(source_path)))
    else:
        stack.enter_context(_active_genome_index_build_lock(work / "source.intake"))
    size = input_size(paths)
    cap = limit_workspace_to_input or (fmt in SUPPORTED_SEQUENCING_SOURCE_FORMATS and size >= 64 << 20)
    stack.enter_context(ImportSpace(work, size, cap=cap))
    # A cache hit can be smaller than one database page. A new build cannot.
    # Reject before creating supporting databases or starting external tools.
    if cap and size < AGI_PAGE_BYTES and not any(work.rglob("*.sqlite")):
        require_capacity(AGI_PAGE_BYTES)
    return work
