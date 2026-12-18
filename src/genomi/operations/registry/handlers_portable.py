"""Confirmed local AGI backup operations. Never expose paths or SQLite errors."""

from __future__ import annotations

import re
import sqlite3

from ...active_genome_index.archive import ArchiveError
from ...active_genome_index.portable import BackupError
from ...active_genome_index.revisions import ActiveGenomeIndexArtifactIntegrityError
from ...runtime.context import agi_portable
from ...active_genome_index._agi_readiness import (
    ActiveGenomeIndexNeedsMigration, ActiveGenomeIndexNeedsReparse, ActiveGenomeIndexSchemaTooNew,
)
from .errors import JsonObject, OperationError


def _requested(params: JsonObject, *keys: str) -> list[str]:
    if params.get("confirmed_by_user") is not True:
        raise OperationError("confirmation_required", "Explicit confirmation is required for this backup operation.")
    if any(not isinstance(params.get(key), str) or not params[key].strip() for key in keys):
        raise OperationError("invalid_params", "Provide all required backup parameters.")
    return [params[key] for key in keys]


def _perform(operation, *args, **kwargs) -> JsonObject:
    try:
        return operation(*args, **kwargs)
    except (OperationError, ActiveGenomeIndexNeedsMigration, ActiveGenomeIndexNeedsReparse, ActiveGenomeIndexSchemaTooNew):
        raise
    except (BackupError, ArchiveError) as exc:
        reason = str(exc)
    except ActiveGenomeIndexArtifactIntegrityError:
        reason = "agi_integrity_failed"
    except OSError:
        reason = "backup_storage_unavailable"
    except ValueError as exc:
        reason = str(exc) if re.fullmatch(r"[a-z][a-z0-9_]{1,95}", str(exc)) else "invalid_backup"
    except (sqlite3.Error, TypeError, KeyError, IndexError, OverflowError, RuntimeError, AttributeError):
        reason = "invalid_backup"
    raise OperationError("agi_backup_failed", "The AGI backup operation failed.", details={"reason": reason})


def _agi_export_backup(params: JsonObject) -> JsonObject:
    snapshot, destination = _requested(params, "agi_snapshot_id", "destination")
    return _perform(agi_portable.export_backup, snapshot, destination)


def _agi_verify_backup(params: JsonObject) -> JsonObject:
    path = params.get("backup")
    if not isinstance(path, str) or not path.strip():
        raise OperationError("invalid_params", "Provide a local backup path.")
    return _perform(agi_portable.verify_backup, path, params.get("sha256"))


def _agi_restore_backup(params: JsonObject) -> JsonObject:
    path, expected, nickname = _requested(params, "backup", "sha256", "user_nickname")
    return _perform(agi_portable.restore_backup, path, expected, nickname.strip())


def _agi_prepare_transfer(params: JsonObject) -> JsonObject:
    return _perform(agi_portable.prepare_transfer)


def _agi_export_transfer(params: JsonObject) -> JsonObject:
    snapshot, destination, recipient = _requested(params, "agi_snapshot_id", "destination", "recipient")
    return _perform(agi_portable.export_transfer, snapshot, destination, recipient,
                    overwrite=params.get("overwrite_file_confirmed_by_user") is True)


def _agi_restore_transfer(params: JsonObject) -> JsonObject:
    path, expected, nickname = _requested(params, "backup", "sha256", "user_nickname")
    if "replace_agi_snapshot_id" in params and params.get("overwrite_index_confirmed_by_user") is not True:
        raise OperationError("confirmation_required", "Confirm replacement of the selected index separately.")
    target = None
    if params.get("overwrite_index_confirmed_by_user") is True:
        target, = _requested(params, "replace_agi_snapshot_id")
    return _perform(agi_portable.restore_transfer, path, expected, nickname.strip(), replace_agi_snapshot_id=target)
