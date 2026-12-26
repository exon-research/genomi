from __future__ import annotations

from pathlib import Path

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed, ActiveGenomeIndexReader
from ...capabilities.clinvar import static_annotation
from ...capabilities.clinvar.inventory import SCAN_ROWS, InvalidInventoryCursor, InventoryPage
from ...runtime.context import context_scope
from ...runtime.paths import CLINVAR_MATCHES_NAME
from .agi_access import open_agi, resolve_agi_record
from .coerce import (
    _bool,
    _list_str,
    _optional_path,
    _path,
    _str,
    _with_context,
)
from .errors import JsonObject, OperationError


def _clinvar_match(params: JsonObject) -> JsonObject:
    # Auth-gated through open_agi (need=VARIANT: matching reads variant sites,
    # final at variants_ready). Personal-genome context comes only from the
    # Active Genome Index, never a raw VCF.
    reader = open_agi(need=ActiveGenomeIndexNeed.VARIANT, action="reading parsed Active Genome Index artifacts", params=params)
    resolved = _with_context(
        params,
        db=True,
        matches=True,
        genome_build=True,
        allow_shared_db_without_vcf=False,
    )
    agi_path = reader.agi_path
    if not agi_path.exists():
        raise OperationError(
            "needs_active_genome_index",
            "Select or parse an Active Genome Index before ClinVar matching.",
        )
    output = (
        resolved.get("output")
        or resolved.get("matches")
        or str(agi_path.with_name(CLINVAR_MATCHES_NAME))
    )
    return static_annotation.match_static_clinvar_from_active_genome_index(
        reader,
        evidence_db=_path(resolved, "db"),
        output=Path(str(output)),
        genome_build=_str(resolved, "genome_build", "GRCh38"),
        force=_bool(resolved, "force"),
        operation="clinvar.match_variants",
        intent="ClinVar matching for this Active Genome Index",
    )


def _clinvar_scan(params: JsonObject) -> JsonObject:
    if params.get("agi_id") and params.get("agi_path"):
        raise OperationError("invalid_params", "Choose one Active Genome Index by agi_id or agi_path.")
    if "cursor" in params and (not params["cursor"] or params.get("force") or params.get("output")):
        raise OperationError("invalid_params", "Use a nonempty cursor without force or output to continue a scan.")
    reader = open_agi(need=ActiveGenomeIndexNeed.VARIANT, action="reading parsed Active Genome Index artifacts", params=params)
    try:
        return scan_agi_candidates(reader, params)
    except InvalidInventoryCursor as exc:
        raise OperationError(
            "invalid_params",
            "This cursor does not match the approved genome, selection or current ClinVar evidence.",
            details={"next_actions": [{"action": "restart_candidate_inventory", "operation": "clinvar.scan_candidates"}]},
        ) from exc


def scan_agi_candidates(
    agi_reader: ActiveGenomeIndexReader, params: JsonObject, *, row_budget: int = SCAN_ROWS,
) -> JsonObject:
    resolved = _with_context(
        params,
        db=True,
        matches=True,
        genome_build=True,
        allow_shared_db_without_vcf=False,
    )
    snapshot = agi_reader.verified_snapshot_id or agi_reader.readiness["agi_snapshot_id"]
    db = _path(resolved, "db")
    explicit_agi = params.get("agi_id") or params.get("agi_path")
    record = resolve_agi_record(params, require_approved=True) if explicit_agi or params.get("db") else None
    registered_db = _optional_path(record or {}, "evidence_db")
    page = InventoryPage.for_scan(
        session=context_scope(),
        agi_snapshot_id=snapshot,
        agi_artifact_sha256=agi_reader.verified_artifact_sha256,
        evidence_db=str(db.resolve()),
        cursor=params.get("cursor"),
        row_budget=row_budget,
        agi_id=record["agi_id"] if explicit_agi and record else None,
        custom_db=bool(params.get("db") and (not registered_db or db.resolve() != registered_db.resolve())),
    )
    materialized = _materialize_clinvar_matches_for_scan(agi_reader, resolved)
    if materialized.get("status") in {"requires_library_install", "source_unavailable"}:
        return materialized
    scan = static_annotation.scan_static_candidates(
        Path(materialized["output"]),
        evidence_db=db,
        output=_optional_path(params, "output"),
        genome_build=_str(resolved, "genome_build", "GRCh38"),
        evidence_groups=_list_str(params, "evidence_groups") or None,
        expected_agi_snapshot_id=snapshot,
        complete_group_rows=True,
        force=_bool(resolved, "force"),
    )
    release = materialized.get("clinvar_evidence") or {}
    scan["clinvar_release"] = {k: release[k] for k in ("source_version", "genome_build") if release.get(k)}
    if "candidates_by_evidence_group" in scan:
        if scan["_inventory_source"]["release"] != release:
            raise OperationError("source_unavailable", "ClinVar release changed during inventory extraction.")
        return page.select(scan)
    return scan


def _materialize_clinvar_matches_for_scan(
    reader: ActiveGenomeIndexReader, resolved: JsonObject
) -> JsonObject:
    agi_path = reader.agi_path
    if not agi_path.exists():
        raise OperationError(
            "needs_active_genome_index",
            "Select or parse an Active Genome Index before ClinVar candidate scanning.",
        )
    output_path = Path(
        str(resolved.get("matches") or agi_path.with_name(CLINVAR_MATCHES_NAME))
    )
    return static_annotation.match_static_clinvar_from_active_genome_index(
        reader,
        evidence_db=_path(resolved, "db"),
        output=output_path,
        genome_build=_str(resolved, "genome_build", "GRCh38"),
        force=_bool(resolved, "force"),
        operation="clinvar.scan_candidates",
        intent="ClinVar candidate scanning for this Active Genome Index",
    )
