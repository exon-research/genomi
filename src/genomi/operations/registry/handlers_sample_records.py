"""Unfiltered observations for direct queries and streamed row joins."""

from __future__ import annotations

from pathlib import Path
from zlib import error as CompressionError

from ...active_genome_index.coordinate_build import require_agi_build
from ...active_genome_index.reader import ActiveGenomeIndexNeed, ActiveGenomeIndexReader, RegionRecordLimit
from ...active_genome_index.record_queries import MAX_RECORDS, query_records
from ...active_genome_index.site_join import join_sites
from ...active_genome_index.site_table import SiteTable
from ...active_genome_index.source_intake.dispatch import SUPPORTED_VARIANT_CALLSET_FORMATS
from ...active_genome_index.source_intake.vcf import vcf_build_confirmed
from ...runtime.row_export import RowExportError, row_export
from .agi_access import approved_agi_record, approved_export, open_agi
from .coerce import _bool, _optional_path, _path
from .errors import JsonObject, OperationError
from .validation import require_params_in_input_schema


def _sample(params: JsonObject) -> tuple[ActiveGenomeIndexReader, JsonObject, Path | None]:
    reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="reading sample records", params=params)
    run = approved_agi_record(params, reader)
    if run.get("agi_source_format") not in SUPPORTED_VARIANT_CALLSET_FORMATS or len(reader.header().samples) != 1:
        raise OperationError(
            "out_of_scope_for_input", "Select a single-sample VCF or gVCF index.",
            details={"coverage_state": "out_of_scope_for_input"},
        )
    if reader.reference_pending:
        raise OperationError(
            "active_genome_index_incomplete", "Complete the reference pass before requesting every overlapping record.",
            details={"reference_pending": True, "next_actions": [
                {"action": "check_reference_pass", "operation": "genomi.describe_context"},
            ]},
        )
    build = require_agi_build(params.get("genome_build"), reader.genome_build)
    mask = params.get("mask")
    if mask:
        if not reader.genome_build or reader.genome_build == "auto":
            raise OperationError("needs_input", "A BED mask requires an index with a known genome build.")
        require_agi_build(mask["genome_build"], reader.genome_build)
        if params.get("genome_build") in (None, "", "auto") and not vcf_build_confirmed(reader):
            raise OperationError(
                "needs_input", "Confirm the sample genome_build before applying a BED mask to an assumed assembly.",
                details={"required": ["genome_build"]},
            )
    scope = {
        "agi_id": run["agi_id"], "agi_snapshot_id": run["agi_snapshot_id"],
        "genome_build": build, "source_format": run["agi_source_format"],
    }
    return reader, scope, _optional_path(mask, "bed") if mask else None


def query(params: JsonObject) -> JsonObject:
    require_params_in_input_schema("active_genome_index.query_records", params)
    reader, scope, mask = _sample(params)
    try:
        result = query_records(reader, params["regions"], mask)
    except RegionRecordLimit as exc:
        raise OperationError("invalid_params", str(exc), details={
            "region_index": exc.region_index, "record_limit": MAX_RECORDS,
        }) from exc
    except (OSError, EOFError, CompressionError, UnicodeError) as exc:
        raise OperationError("needs_file", "Cannot read the supplied BED mask.") from exc
    approved_agi_record(params, reader)
    return {**result, **scope}


def join(params: JsonObject) -> JsonObject:
    require_params_in_input_schema("active_genome_index.join_sites", params)
    reader, scope, mask = _sample(params)
    if not reader.genome_build or reader.genome_build == "auto":
        raise OperationError("needs_input", "A site table requires an index with a known genome build.")
    sites = SiteTable(_path(params, "sites"), scope["genome_build"], params.get("columns"))
    try:
        with row_export(_path(params, "output"), approved_export(params, reader)) as writer:
            try:
                result = join_sites(reader, sites, writer, mask_path=mask, overlaps_only=_bool(params, "overlaps_only"))
            except (FileNotFoundError, EOFError, CompressionError, UnicodeError) as exc:
                raise OperationError("needs_file", "Cannot read the supplied site table or mask.") from exc
    except RowExportError as exc:
        raise OperationError("row_export_failed", str(exc)) from exc
    return {**result, **scope}
