from __future__ import annotations

import contextlib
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
from ...runtime.static_dependencies import _infer_genome_build_from_header, resolve_vcf_build
from ..active_genome_index import (
    ActiveGenomeIndexReader,
    active_genome_index_readiness,
    active_genome_index_summary,
    append_reference_pass,
    connect_existing,
    create_active_genome_index,
    default_agi_path,
)
from .._agi_schema import _active_genome_index_build_lock, _upsert_metadata
from .._agi_build import _cached_active_genome_index_if_usable
from .published import published_cache, release_completed_build, vcf_publication
from ..canonical import _is_bgzip, build_canonical_bgzip
from ..vcf import read_stream_header
from .vcf_stream import VcfStream
from ..import_space import bounded_workspace
from ..identity import read_agi_snapshot_identity, source_content_sha256
from .agi_store import JsonObject, _init_source_evidence_db
from .detection import SourceDetection
from .reference import installed_reference_fasta
from ..text_io import _compression_of, _read_head, open_genomic_binary


def vcf_build_confirmed(reader: ActiveGenomeIndexReader) -> bool:
    """The chosen assembly must be supported independently of an input BED."""
    if not reader.genome_build or reader.genome_build == "auto":
        return False
    metadata = reader.summary()["metadata"]
    if metadata.get("genome_build") != reader.genome_build:
        return False
    basis = metadata.get("genome_build_source")
    if basis == "explicit":
        return True
    if basis == "assumed":
        return False
    return _infer_genome_build_from_header(reader.header()) == reader.genome_build


def _record_build_source(agi_path: Path, snapshot: str, basis: str, member: str | None) -> None:
    """Record provenance on the newly built work file, before publication."""
    with _active_genome_index_build_lock(agi_path):
        if read_agi_snapshot_identity(agi_path).get("agi_snapshot_id") != snapshot:
            raise ValueError("agi_revision_changed")
        with contextlib.closing(connect_existing(agi_path)) as connection:
            _upsert_metadata(connection, "genome_build_source", basis)
            if member is not None:
                _upsert_metadata(connection, "source_member", member)
            connection.commit()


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
    effective_build, basis = resolve_vcf_build(source_path, genome_build)
    intake_content_sha256 = source_content_sha256(source_path)
    agi_path = default_agi_path(source_path)
    readiness = active_genome_index_readiness(agi_path)
    cache = None
    if managed:
        cache = published_cache(
            agi_path, intake_content_sha256,
            agi_id=sample_slug_from_source(source_path, source_format=detection.source_format),
            agi_format=detection.source_format, force=force,
        )
    previous = cache or (agi_path if readiness.get("variants_ready") else None)
    if previous and not force:
        metadata = active_genome_index_summary(previous)["metadata"]
        same_input = metadata.get("source_content_sha256") == intake_content_sha256
        prior_basis = metadata.get("genome_build_source")
        if same_input and basis == "assumed" and prior_basis == "explicit":
            # Preserve an earlier confirmation for exactly these bytes.
            effective_build, basis = metadata["genome_build"], "explicit"
        if (not same_input or metadata.get("source_member") != detection.member_name
                or metadata.get("genome_build") != effective_build
                or (basis == "explicit" and prior_basis not in ("header", "explicit"))):
            # A confirmation changes the evidence. Never patch a sealed revision.
            cache = None
            force = True
    resolved_reference_fasta = Path(reference_fasta) if reference_fasta is not None else None
    if resolved_reference_fasta is None and auto_reference_fasta:
        dependency = installed_reference_fasta(
            effective_build,
            intent="genotype support resolution for VCF/gVCF reference blocks",
        )
        if dependency.get("status") == "installed" and dependency.get("reference_fasta"):
            resolved_reference_fasta = Path(str(dependency["reference_fasta"]))
    project_dir = run_project_dir_for_source(source_path, source_format=detection.source_format)
    work_dir = run_work_dir_for_source(source_path, source_format=detection.source_format)
    evidence_dir = run_evidence_dir_for_source(source_path, source_format=detection.source_format)
    reference_dir = run_reference_dir_for_source(source_path, source_format=detection.source_format)
    db_path = Path(evidence_db) if evidence_db is not None else run_evidence_db_path_for_source(source_path, source_format=detection.source_format)
    shared_db = Path(shared_evidence_db) if shared_evidence_db is not None else shared_evidence_db_path()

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
    reference_job: JsonObject | None = None
    if max_records is None and readiness.get("variants_ready") and not readiness.get("complete") and not force:
        # Phase A already done from a prior call; just make sure the reference
        # tail is (still) being built instead of rebuilding variants.
        agi_result = {
            **read_agi_snapshot_identity(agi_path),
            "status": "variants_ready",
            "active_genome_index_complete": False,
            "reference_pending": True,
            "agi_path": str(agi_path),
        }
    else:
        # Defer native BGZF and plain gVCF, whose seekable copies are a
        # link and a compressed stream respectively. Read archives and other
        # compressed inputs once without reblocking them to disk.
        defer = (not bounded_workspace() and max_records is None and detection.source_format == "gvcf"
                 and not detection.member_name
                 and (_is_bgzip(source_path) or not _compression_of(_read_head(source_path))))
        if defer:
            canonical_path = Path(build_canonical_bgzip(source_path, work_dir, force=force)["canonical_path"])
        else:
            canonical_path = source_path
        cached = _cached_active_genome_index_if_usable(
            canonical_path, cache, include_reference=True, max_records=max_records,
            source_format=effective_agi_source_format, provider=detection.provider,
            genome_build=effective_build, source_content_sha256=intake_content_sha256,
        ) if cache else None
        try:
            with contextlib.ExitStack() as stack:
                stream = None
                if not defer and not cached:
                    bgzf = not detection.member_name and _is_bgzip(source_path)
                    if bgzf:
                        from pysam import BGZFile

                        handle = stack.enter_context(BGZFile(str(source_path), "rb"))
                    else:
                        handle = stack.enter_context(open_genomic_binary(source_path, member_name=detection.member_name))
                    stream = VcfStream(handle, read_stream_header(handle), bgzf=bgzf)
                agi_result = cached or create_active_genome_index(
                    canonical_path, agi_path, include_reference=True, max_records=max_records,
                    parallel_workers=parallel_workers, reuse_existing=not force, defer_reference=defer,
                    source_format=effective_agi_source_format, provider=detection.provider,
                    genome_build=effective_build, source_content_sha256=intake_content_sha256,
                    stream=stream,
                )
        except BaseException:
            if defer and not active_genome_index_readiness(agi_path).get("variants_ready"):
                _discard_canonical(canonical_path)
            raise
        if agi_result["status"] != "cached":
            _record_build_source(agi_path, agi_result["agi_snapshot_id"], basis, detection.member_name)
        if defer and agi_result["status"] != "variants_ready":
            _discard_canonical(canonical_path)
    if agi_result["status"] == "variants_ready":
        reference_job = _enqueue_reference_pass(agi_path, parallel_workers)
        if reference_job is None and active_genome_index_readiness(agi_path).get("complete"):
            # Inline completion rotates the snapshot. Return the final identity
            # and readiness together, including on a resumed reference pass.
            agi_result.update(
                read_agi_snapshot_identity(agi_path), status="completed",
                active_genome_index_complete=True, reference_pending=False,
            )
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
        "source_member": detection.member_name,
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
            if basis == "assumed"
            else []
        ),
    }


def _discard_canonical(path: Path) -> None:
    """Release only the two private names created for a deferred gVCF."""
    path.unlink(missing_ok=True)
    Path(str(path) + ".gzi").unlink(missing_ok=True)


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
