"""Seal the journals an earlier Genomi wrote on this computer.

Opening a journal never seals a plain database: a plain file where a sealed
one belongs is refused. The journals an earlier Genomi wrote are listed once,
the first time a journal is used here or this computer is updated, and only
those are sealed. A listed journal whose folder is not here yet stays listed
until an update finds it. A plain file that appears anywhere else, or later,
is never taken for a journal.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from ....runtime import context as runtime_context
from ....runtime.context.normalize import SESSIONS_DIR_NAME, JsonObject
from ....runtime.context.storage import load_registry
from ....runtime.paths import genomi_data_root
from ....runtime.private_storage import atomic_write_private_json
from ....runtime.sealed_sqlite import SealedStoreError, seal_plain_sqlite
from ....runtime.sqlite_support import LONG_WRITE_BUSY_TIMEOUT_SECONDS
from ._constants import JOURNAL_DB_NAME, JOURNALS_DIR_NAME

_LISTED_NAME = "earlier-journals.json"
_GUARD = threading.Lock()


def _listed_path() -> Path:
    return genomi_data_root() / JOURNALS_DIR_NAME / _LISTED_NAME


def list_earlier_journals_once() -> None:
    """Before the first journal is used on this computer, seal the ones an earlier Genomi left."""
    if not _listed_path().exists():
        seal_earlier_journals()


def seal_earlier_journals() -> JsonObject:
    root = genomi_data_root()
    listed = _listed_path()
    with _GUARD:
        try:
            waiting = [Path(path) for path in json.loads(listed.read_text(encoding="utf-8"))["waiting"]]
        except (OSError, ValueError, KeyError, TypeError):
            session = runtime_context.context_path().parent / JOURNAL_DB_NAME
            waiting = sorted({
                *root.glob(f"{SESSIONS_DIR_NAME}/*/{JOURNAL_DB_NAME}"),
                *root.glob(f"{JOURNALS_DIR_NAME}/projects/*/{JOURNAL_DB_NAME}"),
                *([session] if session.is_file() else []),
                *(
                    Path(str(genome["project_dir"])) / JOURNAL_DB_NAME
                    for genome in load_registry().get("agis", {}).values()
                    if isinstance(genome, dict) and genome.get("project_dir")
                ),
            })
        sealed = not_sealed = 0
        still_waiting: list[Path] = []
        for path in waiting:
            if not path.parent.is_dir():
                still_waiting.append(path)  # Its folder is not here now, as on a drive that is not attached.
                continue
            try:
                sealed += seal_plain_sqlite(path, lock_timeout_seconds=LONG_WRITE_BUSY_TIMEOUT_SECONDS)
            except sqlite3.OperationalError:
                still_waiting.append(path)
                not_sealed += 1
            except sqlite3.DatabaseError:
                not_sealed += 1  # Not a database, so never a journal: it is not tried again.
            except (SealedStoreError, OSError, ValueError):
                still_waiting.append(path)
                not_sealed += 1
        atomic_write_private_json(listed, {"waiting": [str(path) for path in still_waiting]}, private_root=root)
    return {
        "status": "partial" if not_sealed else "completed",
        "sealed_journal_count": sealed,
        "not_sealed_journal_count": not_sealed,
        "waiting_for_folder_count": sum(1 for path in still_waiting if not path.parent.is_dir()),
    }
