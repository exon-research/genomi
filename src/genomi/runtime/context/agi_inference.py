from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ...active_genome_index.active_genome_index import default_agi_path
from ...active_genome_index.identity import read_agi_snapshot_identity
from ...active_genome_index.source_intake.published import published_cache
from ...active_genome_index.revisions import immutable_agi_revision_path, materialize_immutable_agi_revision
from ..paths import (
    ACTIVE_GENOME_INDEX_DB_NAME,
    CLINVAR_CANDIDATES_NAME,
    CLINVAR_MATCHES_NAME,
    expand_user_path,
    run_evidence_db_path_for_source,
    run_evidence_dir_for_source,
    run_output_path_for_source,
    run_project_dir_for_source,
    run_reference_dir_for_source,
    run_work_dir_for_source,
    sample_slug_from_source,
    shared_evidence_db_path,
    vcf_content_hash,
)
from .normalize import JsonObject, _infer_agi_source_format, _now, _outputs_from_result, _path_str


def infer_agi_record(
    agi_intake_source_path: str | Path,
    *,
    agi_source_format: str | None = None,
    operation_result: JsonObject | None = None,
    status: str = "available",
    db: str | Path | None = None,
    agi_path: str | Path | None = None,
    matches: str | Path | None = None,
    shared_db: str | Path | None = None,
    reference_fasta: str | Path | None = None,
    genotype_reference_fasta: str | Path | None = None,
    genome_build: str | None = None,
    root: str | Path | None = None,
) -> JsonObject:
    agi_intake_path = expand_user_path(agi_intake_source_path)
    outputs = _outputs_from_result(operation_result)
    result = operation_result or {}
    effective_format = _infer_agi_source_format(
        agi_intake_path,
        result.get("source_format") or agi_source_format,
    )
    sample_slug = str(
        result.get("sample_slug")
        or sample_slug_from_source(agi_intake_path, source_format=effective_format)
    )
    is_vcf = effective_format in {"vcf", "gvcf"}
    default_agi = (
        default_agi_path(agi_intake_path, root=root)
        if is_vcf
        else run_output_path_for_source(
            agi_intake_path,
            ACTIVE_GENOME_INDEX_DB_NAME,
            source_format=effective_format,
            root=root,
        )
    )
    # Downstream personal artifacts belong to the run across every intake
    # format, independently of the immutable index revision directory.
    work_dir = Path(result.get("work_dir") or run_work_dir_for_source(
        agi_intake_path, source_format=effective_format, root=root
    ))
    default_matches = work_dir / CLINVAR_MATCHES_NAME
    default_candidate_inventory = work_dir / CLINVAR_CANDIDATES_NAME
    resolved_agi_path = Path(agi_path or outputs.get("agi_path") or default_agi)
    if is_vcf and not resolved_agi_path.exists() and resolved_agi_path.resolve() == default_agi.resolve():
        digest = vcf_content_hash(agi_intake_path)
        if digest:
            resolved_agi_path = published_cache(
                default_agi, digest, agi_id=sample_slug, root=root
            ) or resolved_agi_path
    try:
        snapshot_identity = read_agi_snapshot_identity(resolved_agi_path) if resolved_agi_path.is_file() else {}
    except (OSError, ValueError, json.JSONDecodeError, sqlite3.Error):
        snapshot_identity = {}
    agi_revision_path: Path | None = None
    agi_artifact_sha256: str | None = None
    if snapshot_identity:
        revision = materialize_immutable_agi_revision(resolved_agi_path)
        agi_revision_path = Path(str(revision["agi_revision_path"]))
        agi_artifact_sha256 = str(revision["agi_artifact_sha256"])
    if effective_format == "vcf" and agi_revision_path and agi_revision_path == immutable_agi_revision_path(
        default_agi, snapshot_identity["agi_snapshot_id"]
    ):
        # A managed cache hit supplies the immutable path directly. Retain
        # the logical build location for future force builds and selection.
        resolved_agi_path = default_agi
        outputs = {**outputs, "agi_path": str(agi_revision_path)}
    run: JsonObject = {
        "agi_id": sample_slug,
        **snapshot_identity,
        "agi_schema_version": snapshot_identity.get("schema_version"),
        "sample_slug": sample_slug,
        "status": status,
        "agi_intake_source_path": _path_str(result.get("source") or agi_intake_path),
        "agi_source_format": effective_format,
        "agi_source_kind": result.get("source_kind"),
        "agi_source_member": result.get("source_member"),
        "agi_source_provider": result.get("provider"),
        "source_content_sha256": snapshot_identity.get("source_content_sha256") or result.get("source_content_sha256") or vcf_content_hash(agi_intake_path),
        "project_dir": _path_str(
            result.get("project_dir")
            or run_project_dir_for_source(agi_intake_path, source_format=effective_format, root=root)
        ),
        "work_dir": _path_str(work_dir),
        "evidence_dir": _path_str(
            result.get("evidence_dir")
            or run_evidence_dir_for_source(agi_intake_path, source_format=effective_format, root=root)
        ),
        "reference_dir": _path_str(
            result.get("reference_dir")
            or run_reference_dir_for_source(agi_intake_path, source_format=effective_format, root=root)
        ),
        "evidence_db": _path_str(
            db
            or result.get("evidence_db")
            or run_evidence_db_path_for_source(agi_intake_path, source_format=effective_format, root=root)
        ),
        "shared_evidence_db": _path_str(shared_db or result.get("shared_evidence_db") or shared_evidence_db_path(root)),
        "agi_path": _path_str(agi_revision_path or resolved_agi_path),
        "agi_artifact_sha256": agi_artifact_sha256,
        "agi_build_path": (
            _path_str(resolved_agi_path)
            if agi_revision_path is not None
            and agi_revision_path.resolve(strict=False)
            != resolved_agi_path.resolve(strict=False)
            else None
        ),
        "matches": _path_str(matches or outputs.get("clinvar_matches") or default_matches),
        "candidate_inventory": _path_str(outputs.get("clinvar_scan") or default_candidate_inventory),
        "agi_comparable_variant_export": _path_str(
            result.get("agi_comparable_variant_export")
            or outputs.get("exported_primary_variants")
            or outputs.get("exported_variants")
        ),
        "reference_fasta": _path_str(reference_fasta or result.get("reference_fasta")),
        "genotype_reference_fasta": _path_str(genotype_reference_fasta or result.get("genotype_reference_fasta")),
        "genome_build": genome_build or result.get("genome_build") or "auto",
        "outputs": {key: _path_str(value) for key, value in outputs.items()},
        "created_at": _now(),
        "updated_at": _now(),
    }
    return run


def _resolved_intake_source_path(agi_intake_source: str | Path) -> str:
    return str(expand_user_path(agi_intake_source).resolve(strict=False))
