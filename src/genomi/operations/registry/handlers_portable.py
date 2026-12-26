"""Confirmed local AGI backup operations. Never expose paths or SQLite errors."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Callable

from ...active_genome_index.archive import ArchiveError
from ...active_genome_index.portable import BackupError
from ...active_genome_index.revisions import ActiveGenomeIndexArtifactIntegrityError
from ...capabilities.journal import journal
from ...runtime.context import agi_portable
from ...active_genome_index._agi_readiness import (
    ActiveGenomeIndexNeedsMigration, ActiveGenomeIndexNeedsReparse, ActiveGenomeIndexSchemaTooNew,
)
from .errors import JsonObject, OperationError


JOURNAL_TRANSFER_SUFFIX = ".journal.age"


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
    return _perform(
        agi_portable.export_backup,
        snapshot,
        destination,
        include_personal_evidence=params.get("include_personal_evidence") is True,
    )


def _agi_verify_backup(params: JsonObject) -> JsonObject:
    path = params.get("backup")
    if not isinstance(path, str) or not path.strip():
        raise OperationError("invalid_params", "Provide a local backup path.")
    return _perform(agi_portable.verify_backup, path, params.get("sha256"))


def _agi_restore_backup(params: JsonObject) -> JsonObject:
    path, expected, nickname = _requested(params, "backup", "sha256", "user_nickname")
    evidence = None
    if "evidence_bundle" in params or "evidence_bundle_sha256" in params:
        evidence = tuple(_requested(params, "evidence_bundle", "evidence_bundle_sha256"))
    return _perform(
        agi_portable.restore_backup,
        path,
        expected,
        nickname.strip(),
        evidence_bundle_spec=evidence,
    )


def _agi_prepare_transfer(params: JsonObject) -> JsonObject:
    return _perform(agi_portable.prepare_transfer)


def _agi_export_transfer(params: JsonObject) -> JsonObject:
    snapshot, destination, recipient = _requested(params, "agi_snapshot_id", "destination", "recipient")

    def write_journal(path: Path) -> JsonObject:
        try:
            return journal.write_genome_records(path, agi_snapshot_id=snapshot)
        except journal.JournalError as exc:
            raise BackupError(exc.code) from exc

    result = _perform(agi_portable.export_transfer, snapshot, destination, recipient,
                      overwrite=params.get("overwrite_file_confirmed_by_user") is True,
                      companion=(write_journal, JOURNAL_TRANSFER_SUFFIX),
                      include_personal_evidence=params.get("include_personal_evidence") is True)
    for key in ("file_name", "sha256", "size_bytes"):
        if f"companion_{key}" in result:
            result[f"journal_{key}"] = result.pop(f"companion_{key}")
    return result


def _read_transfer_journal(
    path: Path | None, copied_from_agi_snapshot_id: str, replaced: tuple[Path, str] | None,
) -> Callable[[tuple[str, str]], JsonObject]:
    """Refuse a journal that is malformed or belongs to another index before the index is kept.

    Writing the checked records happens once the index is selected. If that write
    fails the index stays restored and the result says the journal did not arrive.
    """
    try:
        keep = journal.read_genome_records(path, copied_from_agi_snapshot_id=copied_from_agi_snapshot_id, replaced=replaced)
    except journal.JournalError as exc:
        if exc.details:
            raise OperationError(exc.code, exc.message, details=exc.details) from exc
        raise BackupError(exc.code) from exc

    def keep_journal(destination: tuple[str, str]) -> JsonObject:
        try:
            return keep(destination)
        except (journal.JournalError, sqlite3.Error, OSError):
            return {"warnings": ["transfer_journal_not_restored:repeat_restore_with_the_same_files"]}

    return keep_journal


def _keep_replaced_journal(
    replaced_project_dir: Path, replaced_agi_id: str, destination: tuple[str, str],
) -> JsonObject:
    try:
        return journal.carry_replaced_genome_records(replaced_project_dir, replaced_agi_id, destination=destination)
    except (journal.JournalError, sqlite3.Error, OSError):
        return {"warnings": ["replaced_index_journal_not_kept:read_it_by_selecting_the_replaced_index"]}


def _agi_restore_transfer(params: JsonObject) -> JsonObject:
    path, expected, nickname = _requested(params, "backup", "sha256", "user_nickname")
    if "replace_agi_snapshot_id" in params and params.get("overwrite_index_confirmed_by_user") is not True:
        raise OperationError("confirmation_required", "Confirm replacement of the selected index separately.")
    target = None
    if params.get("overwrite_index_confirmed_by_user") is True:
        target, = _requested(params, "replace_agi_snapshot_id")
    carried = None
    if "journal" in params or "journal_sha256" in params:
        carried = tuple(_requested(params, "journal", "journal_sha256"))
    carried_evidence = None
    if "evidence" in params or "evidence_sha256" in params:
        carried_evidence = tuple(_requested(params, "evidence", "evidence_sha256"))
    return _perform(agi_portable.restore_transfer, path, expected, nickname.strip(), replace_agi_snapshot_id=target,
                    companion=carried, read_companion=_read_transfer_journal, keep_replaced=_keep_replaced_journal,
                    evidence=carried_evidence)
