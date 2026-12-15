from __future__ import annotations

import contextlib
import shutil
from pathlib import Path
from typing import Any

from ...runtime.paths import (
    run_evidence_db_path_for_source,
    run_evidence_dir_for_source,
    run_project_dir_for_source,
    run_reference_dir_for_source,
    run_work_dir_for_source,
    sample_slug_from_source,
    shared_evidence_db_path,
)
from ...runtime.static_dependencies import genome_build_is_assumed, resolve_genome_build
from ..active_genome_index import (
    active_genome_index_readiness,
    append_reference_pass,
    connect_existing,
    create_active_genome_index,
    default_agi_path,
)
from .._agi_schema import _upsert_metadata
from .._agi_build import _cached_active_genome_index_if_usable
from .published import published_cache, release_completed_build, vcf_publication
from ..canonical import build_canonical_bgzip
from ..identity import read_agi_snapshot_identity, source_content_sha256
from .agi_store import JsonObject, _init_source_evidence_db
from .detection import SourceDetection
from .reference import installed_reference_fasta
from .text_io import open_genomic_binary


def _parse_vcf_active_genome_index(
    source_path: Path,
    *,
    detection: SourceDetection,
    evidence_db: str | Path | None,
    source_evidence_db: str | Path | None,
    shared_evidence_db: str | Path | None,
    reference_fasta: str | Path | None,
    auto_reference_fasta: bool,
    genome_build: str,
    force: bool,
    max_records: int | None,
    parallel_workers: int | None,
    agi_source_format: str | None = None,
    managed: bool = False,
) -> JsonObject:
    effective_agi_source_format = agi_source_format or detection.source_format
    effective_build = resolve_genome_build(source_path, genome_build)
    resolved_reference_fasta = Path(reference_fasta) if reference_fasta is not None else None
    if resolved_reference_fasta is None and auto_reference_fasta:
        dependency = installed_reference_fasta(
            effective_build,
            intent="genotype support resolution for VCF/gVCF reference blocks",
        )
        if dependency.get("status") == "installed" and dependency.get("reference_fasta"):
            resolved_reference_fasta = Path(str(dependency["reference_fasta"]))
    intake_content_sha256 = source_content_sha256(source_path)
    project_dir = run_project_dir_for_source(source_path, source_format=detection.source_format)
    work_dir = run_work_dir_for_source(source_path, source_format=detection.source_format)
    evidence_dir = run_evidence_dir_for_source(source_path, source_format=detection.source_format)
    reference_dir = run_reference_dir_for_source(source_path, source_format=detection.source_format)
    db_path = Path(evidence_db) if evidence_db is not None else run_evidence_db_path_for_source(source_path, source_format=detection.source_format)
    shared_db = Path(shared_evidence_db) if shared_evidence_db is not None else shared_evidence_db_path()
    agi_path = default_agi_path(source_path)

    project_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    reference_dir.mkdir(parents=True, exist_ok=True)
    _init_source_evidence_db(
        db_path,
        source_path,
        source_format=detection.source_format,
        source_evidence_db=source_evidence_db,
        shared_evidence_db=shared_db,
    )
    # Plain callsets include scattered hom-ref and no-call genotypes. Store
    # them with the variants so the first query sees one complete revision.
    # Defer only a reference-confidence tail. Always resume a pending build.
    readiness = active_genome_index_readiness(agi_path)
    reference_job: JsonObject | None = None
    if max_records is None and readiness.get("variants_ready") and not readiness.get("complete") and not force:
        # Phase A already done from a prior call; just make sure the reference
        # tail is (still) being built instead of rebuilding variants.
        agi_result = {
            "status": "variants_ready",
            "active_genome_index_complete": False,
            "reference_pending": True,
            "agi_path": str(agi_path),
        }
        reference_job = _enqueue_reference_pass(agi_path, parallel_workers)
    else:
        intake_for_canonical = _materialize_vcf_intake_for_canonical(source_path, detection=detection, work_dir=work_dir, force=force)
        try:
            canonical_result = build_canonical_bgzip(intake_for_canonical, work_dir, force=force)
        finally:
            if intake_for_canonical != source_path:
                with contextlib.suppress(FileNotFoundError):
                    intake_for_canonical.unlink()
        canonical_path = Path(canonical_result["canonical_path"])
        cache = None
        if managed:
            cache = published_cache(
                agi_path, intake_content_sha256,
                agi_id=sample_slug_from_source(source_path, source_format=detection.source_format),
                agi_format=detection.source_format, force=force,
            )
        cached = _cached_active_genome_index_if_usable(
            canonical_path, cache, include_reference=True, max_records=max_records,
            source_format=effective_agi_source_format, provider=detection.provider,
            genome_build=effective_build, source_content_sha256=intake_content_sha256,
        ) if cache else None
        agi_result = cached or create_active_genome_index(
            canonical_path,
            agi_path,
            include_reference=True,
            max_records=max_records,
            parallel_workers=parallel_workers,
            reuse_existing=not force,
            defer_reference=max_records is None and detection.source_format == "gvcf",
            source_format=effective_agi_source_format,
            provider=detection.provider,
            genome_build=effective_build,
            source_content_sha256=intake_content_sha256,
        )
        # The canonical the index adopted as its source of record
        # (metadata.vcf_path) must outlive this call: a deferred reference pass
        # (Phase B) reads it, and every resume reuses it. So drop only a
        # *redundant* work-dir copy — present when create_active_genome_index
        # materialized its own separate per-index canonical (a different path).
        # When the index adopted this very file, keep it: Phase B reclaims it
        # once the reference tail lands. A single-phase complete build has no
        # later reader, so its canonical is disposable right away.
        index_canonical = Path(str(agi_result.get("vcf_path") or ""))
        if agi_result.get("status") == "variants_ready":
            _discard_canonical(canonical_path, keep=index_canonical)
            reference_job = _enqueue_reference_pass(agi_path, parallel_workers)
        else:
            _discard_canonical(canonical_path, keep=None)
            from ..canonical import canonical_paths_for_active_genome_index
            if index_canonical == canonical_paths_for_active_genome_index(agi_path)[0]:
                _discard_canonical(index_canonical, keep=None)
    outputs: dict[str, Any] = {"agi_path": agi_result["agi_path"]}
    if reference_job is not None:
        outputs["reference_pass_job_id"] = reference_job.get("job_id")
        outputs["reference_pass_job_path"] = reference_job.get("job_path")
    return {
        "workflow_area": "active-genome-index",
        "status": "completed",
        "source": str(source_path),
        "source_format": detection.source_format,
        "source_kind": detection.source_kind,
        "provider": detection.provider,
        "annotation_scope": "active_genome_index",
        "sample_slug": sample_slug_from_source(source_path, source_format=detection.source_format),
        "genome_build": effective_build,
        "reference_fasta": str(resolved_reference_fasta) if resolved_reference_fasta is not None else None,
        "evidence_db": str(db_path),
        "shared_evidence_db": str(shared_db),
        "project_dir": str(project_dir),
        "work_dir": str(work_dir),
        "evidence_dir": str(evidence_dir),
        "reference_dir": str(reference_dir),
        "outputs": outputs,
        "steps": [
            {
                "name": "build-active-genome-index",
                "result": agi_result,
                "reason": "The VCF/gVCF is digitized into an Active Genome Index for targeted sample lookup.",
            }
        ],
        "warnings": (
            [{"code": "genome_build_assumed:confirm_build_or_reparse_with_genome_build", "assumed_genome_build": effective_build}]
            if genome_build_is_assumed(source_path, genome_build)
            else []
        ),
    }


def _discard_canonical(path: Path, *, keep: Path | None) -> None:
    """Unlink a canonical bgzip (and its .gzi) unless it is the file to keep.

    `keep` is the canonical the index adopted as metadata.vcf_path; never delete
    that one here — Phase B (or a resume) still needs it.
    """
    if path == Path(""):
        return
    try:
        if keep is not None and path.resolve() == keep.resolve():
            return
    except OSError:
        if keep is not None and str(path) == str(keep):
            return
    for stale in (path, Path(str(path) + ".gzi")):
        with contextlib.suppress(FileNotFoundError):
            stale.unlink()


def _materialize_vcf_intake_for_canonical(
    source_path: Path,
    *,
    detection: SourceDetection,
    work_dir: Path,
    force: bool,
) -> Path:
    """Return a VCF-like file path that `build_canonical_bgzip` can read.

    Detection peels zip/tar archives to classify their genomic member. The
    canonical builder works on bare files, so archive-backed VCF/gVCF sources
    need the selected member streamed to a temporary plain VCF first. Bare
    gzip/bzip2/xz VCFs stay on the fast path and are handled by the canonical
    builder's compression sniffing.
    """
    if detection.member_name is None:
        return source_path
    extracted = work_dir / "source" / "selected-archive-member.vcf"
    if extracted.exists() and not force:
        return extracted
    extracted.parent.mkdir(parents=True, exist_ok=True)
    tmp = extracted.with_suffix(extracted.suffix + ".tmp")
    with open_genomic_binary(source_path, member_name=detection.member_name) as source, tmp.open("wb") as output:
        shutil.copyfileobj(source, output)
    tmp.replace(extracted)
    return extracted


def finish_reference_pass(agi_path: Path, parallel_workers: int | None) -> tuple[JsonObject, str | None]:
    """Publish the reference tail only for its own committed variant snapshot."""
    from ...runtime.context import register_current_agi_build_revision

    # The detached worker may run before the intake has finished archiving
    # its inputs. It must not take the previous import's ownership or archive.
    with vcf_publication(agi_path):
        pending = read_agi_snapshot_identity(agi_path).get("agi_snapshot_id")
        result = append_reference_pass(agi_path, parallel_workers=parallel_workers)
        if result.get("active_genome_index_complete") and pending:
            run = register_current_agi_build_revision(agi_path, expected_snapshot_id=pending)
            if run and run.get("agi_snapshot_id"):
                result["agi_path"] = run["agi_path"]
                release_completed_build(run)
                return result, run["agi_snapshot_id"]
        return result, None


def _enqueue_reference_pass(agi_path: Path, parallel_workers: int | None) -> JsonObject | None:
    """Run Phase B (the reference-block tail) — inline or as a detached job.

    When background jobs are disabled (the synchronous test/CLI default), run
    the reference pass inline so the index reaches `completed` within this call.
    Otherwise launch it through the standard job machinery (job_id, heartbeat,
    dead-worker detection, check_background_job polling); start_operation_job
    dedups on operation+params, so a duplicate parse_source call attaches to the
    running reference job instead of starting a second one, and we persist the
    job_id onto the index so readiness can later report whether that worker is
    alive, done, or dead. Best-effort throughout: if Phase B can't be launched
    the variants_ready index is still fully usable, so we swallow rather than
    fail the parse.
    """
    from ...runtime import background_jobs

    if not background_jobs.background_enabled():
        with contextlib.suppress(Exception):
            append_reference_pass(agi_path, parallel_workers=parallel_workers)
        return None

    params: JsonObject = {"agi_path": str(agi_path)}
    if parallel_workers is not None:
        params["parallel_workers"] = parallel_workers
    try:
        job = background_jobs.start_operation_job("active_genome_index.build_reference_pass", params)
    except Exception:
        return None
    _record_reference_pass_job(agi_path, job)
    return job


def _record_reference_pass_job(agi_path: Path, job: JsonObject | None) -> None:
    """Persist the reference-pass job id onto the index so readiness can find it.

    Lets active_genome_index_readiness tell a still-running Phase B from a dead
    one (instead of reporting reference_pending forever). Best-effort.
    """
    if not isinstance(job, dict):
        return
    job_id = job.get("job_id")
    if not job_id:
        return
    try:
        with connect_existing(agi_path) as connection:
            _upsert_metadata(connection, "reference_pass_job_id", str(job_id))
            job_path = job.get("job_path")
            if job_path:
                _upsert_metadata(connection, "reference_pass_job_path", str(job_path))
            connection.commit()
    except Exception:
        pass
