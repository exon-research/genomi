from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed, ActiveGenomeIndexReader
from ...capabilities.clinvar import matched_records, static_annotation
from ...capabilities.clinvar.inventory import SCAN_ROWS, InvalidInventoryCursor, InventoryPage
from ...evidence.store.clinvar_files import output_paths, require_separate_output
from ...runtime.context import context_scope
from ...runtime.context.agi_originals import registered_originals
from ...runtime.paths import CLINVAR_MATCHES_NAME
from ...runtime.row_export import RowExportError, row_export
from .agi_access import approved_agi_record, approved_export, evidence_store_target, open_agi
from .coerce import (
    _bool,
    _list_str,
    _optional_path,
    _path,
    _str,
    _with_context,
)
from .errors import JsonObject, OperationError
from .validation import require_params_in_input_schema


def _private_output(params: JsonObject, reader: ActiveGenomeIndexReader) -> Path | None:
    """Protect the approved intake files, including members outside the index directory."""
    output = _optional_path(params, "output")
    if output is None:
        return None
    run = approved_agi_record(params, reader)
    inputs = [Path(run[key]) for key in ("agi_intake_source_path", "agi_build_path") if run.get(key)]
    # New destinations remain usable when a previous intake manifest is offline.
    if (
        run.get("agi_source_format") in {"multi", "fastq"}
        and run.get("agi_intake_source_path")
        and any(path.exists() for path in output_paths(output))
    ):
        inputs.extend(registered_originals(run))
    require_separate_output(output, *inputs)
    return output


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
        _private_output(params, reader)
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
    require_params_in_input_schema("clinvar.scan_candidates", params)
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
    agi_id, custom_db = evidence_store_target(params, agi_reader)
    page = InventoryPage.for_scan(
        session=context_scope(),
        agi_snapshot_id=snapshot,
        agi_artifact_sha256=agi_reader.verified_artifact_sha256,
        evidence_db=str(db.resolve()),
        cursor=params.get("cursor"),
        row_budget=row_budget,
        agi_id=agi_id,
        custom_db=custom_db,
    )
    output = _private_output(params, agi_reader)
    materialized = _materialize_clinvar_matches(agi_reader, resolved, operation="clinvar.scan_candidates")
    if materialized.get("status") in {"requires_library_install", "source_unavailable"}:
        return materialized
    scan = static_annotation.scan_static_candidates(
        Path(materialized["output"]),
        evidence_db=db,
        output=output,
        genome_build=_str(resolved, "genome_build", "GRCh38"),
        evidence_groups=_list_str(params, "evidence_groups") or None,
        expected_agi_snapshot_id=snapshot,
        complete_group_rows=True,
        force=_bool(resolved, "force"),
    )
    release = materialized.get("clinvar_evidence") or {}
    scan["clinvar_release"] = {k: release[k] for k in ("source_version", "genome_build") if release.get(k)}
    if "clinvar_compaction" in materialized:
        scan["clinvar_compaction"] = materialized["clinvar_compaction"]
    if "candidates_by_evidence_group" in scan:
        if scan["_inventory_source"]["release"] != release:
            raise OperationError("source_unavailable", "ClinVar release changed during inventory extraction.")
        return page.select(scan)
    return scan


def _materialize_clinvar_matches(
    reader: ActiveGenomeIndexReader, resolved: JsonObject, *, operation: str, include_trimmed_sample_alleles: bool = False
) -> JsonObject:
    agi_path = reader.agi_path
    if not agi_path.exists():
        raise OperationError(
            "needs_active_genome_index",
            "Select or parse an Active Genome Index before querying ClinVar.",
        )
    output_path = Path(
        str(resolved.get("matches") or agi_path.with_name(CLINVAR_MATCHES_NAME))
    )
    if include_trimmed_sample_alleles:
        # Keep supplemental evidence out of the exact inventory and snapshots.
        output_path = output_path.with_suffix(".trimmed-query.jsonl")
    return static_annotation.match_static_clinvar_from_active_genome_index(
        reader,
        include_trimmed_sample_alleles=include_trimmed_sample_alleles,
        evidence_db=_path(resolved, "db"),
        output=output_path,
        genome_build=_str(resolved, "genome_build", "GRCh38"),
        force=_bool(resolved, "force"),
        operation=operation,
        intent="ClinVar matching for this Active Genome Index",
    )


def _clinvar_query_matches(params: JsonObject) -> JsonObject:
    operation = "clinvar.query_matches"
    output = _optional_path(params, "output")
    if output and "cursor" in params:
        raise OperationError("invalid_params", "Export the entire match selection without a cursor.")
    try:
        selection = matched_records.Selection.from_params(params)
    except ValueError as exc:
        raise OperationError("invalid_params", str(exc)) from exc
    reader = open_agi(need=ActiveGenomeIndexNeed.VARIANT, action="reading parsed Active Genome Index artifacts", params=params)
    resolved = _with_context(params, db=True, matches=True, genome_build=True, allow_shared_db_without_vcf=False)
    agi_id, custom_db = evidence_store_target(params, reader)
    materialized = _materialize_clinvar_matches(
        reader, resolved, operation=operation, include_trimmed_sample_alleles=selection.include_trimmed_sample_alleles
    )
    if materialized.get("status") in {"requires_library_install", "source_unavailable"}:
        return materialized
    if unavailable := matched_records.incomplete_release(materialized, selection):
        return unavailable
    try:
        with row_export(output, approved_export(params, reader)) if output else nullcontext() as export:
            return matched_records.query_matches(
                materialized, selection, cursor=params.get("cursor"), session=context_scope(), agi_id=agi_id,
                agi_snapshot_id=reader.verified_snapshot_id or reader.readiness["agi_snapshot_id"],
                agi_artifact_sha256=reader.verified_artifact_sha256,
                evidence_db=_path(resolved, "db"), custom_db=custom_db, export=export,
            )
    except OperationError:
        raise
    except RowExportError as exc:
        raise OperationError("row_export_failed", str(exc)) from exc
    except matched_records.InvalidMatchCursor as exc:
        raise OperationError(
            "invalid_params", "Restart this ClinVar query with the approved genome, filters and current release.",
            details={"next_actions": [{"action": "restart_match_query", "operation": operation}]},
        ) from exc
    except (OSError, ValueError) as exc:
        raise OperationError("source_unavailable", "ClinVar match records could not be verified for this genome.") from exc
