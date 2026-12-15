"""Session-scoped storage and integrity operations. Keep local paths private."""

from __future__ import annotations

import re
import sqlite3

from ...active_genome_index.revisions import ActiveGenomeIndexArtifactIntegrityError
from ...runtime.context import agi_preservation
from ...active_genome_index._agi_readiness import (
    ActiveGenomeIndexNeedsMigration, ActiveGenomeIndexNeedsReparse, ActiveGenomeIndexSchemaTooNew,
)
from .errors import JsonObject, OperationError


def preservation_error(exc):
    if isinstance(exc, ActiveGenomeIndexArtifactIntegrityError):
        reason = "agi_integrity_failed"
    elif isinstance(exc, ValueError) and re.fullmatch("[a-z][a-z0-9_]{1,95}", str(exc)):
        reason = str(exc)
    else:
        reason = "agi_preservation_unavailable"
    details = {"reason": reason}
    if isinstance(exc, agi_preservation.ArchiveVerificationError):
        details.update(analysis_snapshot="verified", original_bytes="failed")
    return OperationError("agi_preservation_failed", "The AGI storage operation failed.", details=details)


def _perform(action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except (ActiveGenomeIndexNeedsMigration, ActiveGenomeIndexNeedsReparse, ActiveGenomeIndexSchemaTooNew):
        raise
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, OverflowError, sqlite3.Error) as exc:
        raise preservation_error(exc) from None


def _confirm(params):
    if params.get("confirmed_by_user") is not True:
        raise OperationError("confirmation_required", "This storage operation requires explicit user confirmation.")


def _agi_archive_originals(params: JsonObject) -> JsonObject:
    _confirm(params)
    sources = params.get("sources")
    if sources != "registered_originals" and (
        not isinstance(sources, list) or not sources or not all(isinstance(p, str) and p.strip() for p in sources)
    ):
        raise OperationError("invalid_params", "Provide the complete list of confirmed original paths.")
    return _perform(agi_preservation.archive_originals, params.get("agi_snapshot_id"), sources)


def _agi_extract_originals(params: JsonObject) -> JsonObject:
    _confirm(params)
    if not isinstance(params.get("destination"), str) or not params["destination"].strip():
        raise OperationError("invalid_params", "Provide a new destination directory.")
    return _perform(agi_preservation.extract_originals, params.get("agi_snapshot_id"), params["destination"])


def _agi_verify_integrity(params: JsonObject) -> JsonObject:
    return _perform(agi_preservation.verify_integrity, params.get("agi_snapshot_id"))


def _agi_collect_archive(params: JsonObject) -> JsonObject:
    _confirm(params)
    return _perform(agi_preservation.collect_archive, dry_run=params.get("dry_run", True))


def _agi_inspect_reads(params: JsonObject) -> JsonObject:
    return _perform(agi_preservation.inspect_reads, params.get("agi_snapshot_id"), params.get("member"),
                    params.get("region"), params.get("limit", 50), params.get("reference_fasta"))


def _agi_reanalyze(params: JsonObject) -> JsonObject:
    from ...runtime.context.agi_reanalysis import reanalyze
    _confirm(params)
    return _perform(reanalyze, params.get("agi_snapshot_id"), params.get("reference_fasta"))
