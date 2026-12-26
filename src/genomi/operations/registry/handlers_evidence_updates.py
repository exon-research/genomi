from __future__ import annotations

from pathlib import Path

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed, ActiveGenomeIndexReader
from ...capabilities.evidence_updates import operations as evidence_update_operations
from ...capabilities.evidence_updates import snapshot_store
from ...runtime.paths import CLINVAR_MATCHES_NAME
from .agi_access import approved_agi_record, open_agi
from .coerce import _int, _optional_str, _path, _str, _with_context
from .errors import JsonObject, OperationError


def _evidence_updates_record_finding_snapshot(params: JsonObject) -> JsonObject:
    if refusal := evidence_update_operations.refuse_untracked_source(
        evidence_update_operations.RECORD_OPERATION, params.get("source", evidence_update_operations.CLINVAR_SOURCE)
    ):
        return refusal
    reader, reading_inputs = _approved_genome_reading_inputs(
        params, action="recording a finding snapshot for the Active Genome Index"
    )
    return evidence_update_operations.record_finding_snapshot(
        reader,
        source=_str(params, "source", evidence_update_operations.CLINVAR_SOURCE),
        **reading_inputs,
    )


def _evidence_updates_compare_finding_snapshot(params: JsonObject) -> JsonObject:
    if refusal := evidence_update_operations.refuse_untracked_source(
        evidence_update_operations.COMPARE_OPERATION, params.get("source", evidence_update_operations.CLINVAR_SOURCE)
    ):
        return refusal
    limit = _int(params, "limit", evidence_update_operations.DEFAULT_CHANGE_LIMIT)
    if not 1 <= limit <= 100:
        raise OperationError("invalid_params", "limit must be between 1 and 100")
    reader, reading_inputs = _approved_genome_reading_inputs(
        params, need=ActiveGenomeIndexNeed.REFERENCE, action="comparing Active Genome Index findings against a finding snapshot"
    )
    return evidence_update_operations.compare_finding_snapshot(
        reader,
        source=_str(params, "source", evidence_update_operations.CLINVAR_SOURCE),
        finding_snapshot_id=_optional_str(params, "finding_snapshot_id"),
        limit=limit,
        cursor=_optional_str(params, "cursor"),
        **reading_inputs,
    )


def _approved_genome_reading_inputs(
    params: JsonObject, *, action: str, need: ActiveGenomeIndexNeed = ActiveGenomeIndexNeed.VARIANT,
) -> tuple[ActiveGenomeIndexReader, JsonObject]:
    """The session-approved genome's reader and its own evidence store, match file, and snapshot store.

    Snapshots live in the genome's work directory, so they are reached only
    through an Active Genome Index this session has approved.
    """

    reader = open_agi(need=need, action=action, params=params)
    reader.ensure_ready()
    agi_record = approved_agi_record(params, reader)
    agi_work_dir = agi_record.get("work_dir")
    if not agi_work_dir:
        raise OperationError(
            "missing_context",
            f"The selected Active Genome Index has no work directory; re-run genomi.parse_source before {action}.",
        )
    # ClinVar is read from this genome's own evidence store and the installed library only.
    resolved = _with_context(
        {"agi_id": agi_record["agi_id"]},
        db=True,
        matches=True,
        genome_build=True,
        allow_shared_db_without_vcf=False,
    )
    return reader, {
        "store": snapshot_store.store_path(agi_work_dir),
        "agi_work_dir": Path(str(agi_work_dir)),
        "agi_id": agi_record["agi_id"],
        "agi_snapshot_id": reader.verified_snapshot_id or agi_record.get("agi_snapshot_id"),
        "evidence_db": _path(resolved, "db"),
        "matches": Path(str(resolved.get("matches") or Path(str(agi_work_dir)) / CLINVAR_MATCHES_NAME)),
        "genome_build": _str(resolved, "genome_build", "GRCh38"),
    }
