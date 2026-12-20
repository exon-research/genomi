"""Select and pin the public ClinVar release used for a run's annotations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ....evidence import build_clinvar_gene_index, build_clinvar_rsid_index, import_clinvar_vcf
from ....evidence.store.clinvar_compaction import bind_installed_clinvar
from ....evidence.store.clinvar_index import IncompleteClinVarRelease
from ....evidence.store.connection import _install_linked_shared_views, _schema_is_current, connect_evidence
from ....runtime.handoff import attach_evidence_context, workflow_step
from ....runtime.libraries import manager as library_manager


def library_name_for_clinvar(genome_build: str) -> str:
    return f"clinvar-{genome_build.strip().lower()}"


def _has_clinvar_evidence(evidence_db: Path, genome_build: str) -> bool:
    if not evidence_db.is_file():
        return False
    try:
        with connect_evidence(evidence_db) as connection:
            if not _schema_is_current(connection):
                return False
            _install_linked_shared_views(connection)
            return connection.execute(
                "select 1 from clinvar_variants where genome_build = ? limit 1", (genome_build,)
            ).fetchone() is not None
    except FileNotFoundError:
        return False


def _resolve_clinvar_cache_build(
    db_path: Path,
    sample_build: str,
    *,
    operation: str,
    intent: str,
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """Prefer same-build evidence and allow cross-build matching only with liftover."""
    other = "GRCh37" if sample_build == "GRCh38" else "GRCh38"
    for build in (sample_build, other):
        if build != sample_build and not library_manager.status("liftover-chains")["installed"]:
            break
        library = library_name_for_clinvar(build)
        if library_manager.status(library)["installed"]:
            try:
                prepared = bind_installed_clinvar(db_path, build)
            except IncompleteClinVarRelease:
                return build, {
                    "status": "source_unavailable", "library": library,
                    "reason": "incomplete_clinvar_release", "operation": operation,
                }, None
            return build, None, prepared.get("clinvar_compaction")
        if _has_clinvar_evidence(db_path, build):
            return build, None, None

    request = library_manager.missing_request(
        library_name_for_clinvar(sample_build), intent=intent, operation=operation, genome_build=sample_build,
    )
    return sample_build, attach_evidence_context(
        request,
        "static",
        reason="ClinVar matching requires a compatible library and, for cross-build matching, liftover chains.",
    ), None


def _reusable_static_db_with_clinvar(
    run_db: Path,
    shared_db: Path,
    genome_build: str,
    *,
    preferred_db: Path | None = None,
) -> Path:
    if preferred_db is not None and _has_clinvar_evidence(preferred_db, genome_build):
        return preferred_db
    if shared_db.exists() and _has_clinvar_evidence(shared_db, genome_build):
        return shared_db
    return run_db


def prepare_static_clinvar(
    db: Path,
    shared_db: Path,
    build: str,
    vcf: str | Path | None,
    *,
    installed: dict[str, Any] | None,
    sync_shared: bool,
    force: bool,
) -> list[dict[str, Any]]:
    """Materialize the managed release or index a deliberately selected local import."""
    if (
        sync_shared and vcf is not None and installed and installed["installed"]
        and Path(vcf).resolve() == Path(installed["required_paths"][0]).resolve()
    ):
        prepared = bind_installed_clinvar(db, build)
        counts = prepared["metadata"]["clinvar_counts"]
        return [workflow_step(
            "import-clinvar",
            {
                "status": prepared["status"],
                **({"clinvar_compaction": prepared["clinvar_compaction"]} if "clinvar_compaction" in prepared else {}),
                "source": str(vcf),
                "source_version": prepared["metadata"]["clinvar_source_version"],
                "genome_build": build,
                "scanned_records": counts["records"],
                "inserted_alleles": counts["alleles"],
                "gene_links": counts["gene_links"],
                "rsid_links": counts["rsid_links"],
            },
            "static",
            reason="The installed ClinVar release and its gene and rsID indexes are ready for sample matching.",
        )]

    steps = []
    if vcf is not None:
        steps.append(workflow_step(
            "import-clinvar", import_clinvar_vcf(vcf, db, genome_build=build, force=force), "static",
            reason="Imported ClinVar rows need a gene index before exact sample matching.",
        ))
    reusable = _reusable_static_db_with_clinvar(db, shared_db, build, preferred_db=db if vcf else None)
    steps.append(workflow_step(
        "index-clinvar-genes", build_clinvar_gene_index(reusable, force=force), "static",
        reason="The ClinVar gene index is ready for exact allele matching.",
    ))
    steps.append(workflow_step(
        "index-clinvar-rsids", build_clinvar_rsid_index(reusable, force=force), "static",
        reason="The ClinVar rsID index is ready for matching.",
    ))
    return steps
