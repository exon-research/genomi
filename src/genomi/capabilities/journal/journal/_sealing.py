"""Seal the journals an earlier Genomi wrote on this computer.

Opening a journal never seals a plain database: a plain file where a sealed
one belongs is refused. The journals an earlier Genomi wrote are listed once,
the first time a journal is used here or this computer is updated, and only
those are sealed. A listed journal that cannot be sealed yet, because its
folder is not here or another program holds it, stays listed and is sealed
when it is next used or this computer is updated. A plain file that appears
anywhere else, or later, is never taken for a journal.

The list is sealed with a key of its own, so nobody can add a file to it, and
that key marks the listing as done: removing or altering the list empties it.
A computer that already holds a sealed journal has no earlier journals left
to list.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import sqlite3
import threading
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ....runtime import context as runtime_context
from ....runtime.context.normalize import SESSIONS_DIR_NAME, JsonObject
from ....runtime.context.storage import load_registry
from ....runtime.paths import genomi_data_root
from ....runtime.private_storage import atomic_write_private_text
from ....runtime.sealed_sqlite import SealedStoreError, is_sealed, seal_plain_sqlite
from ....runtime.sqlite_support import LONG_WRITE_BUSY_TIMEOUT_SECONDS
from ....runtime.store_keys import create_key, find_key
from ._constants import JOURNAL_DB_NAME, JOURNALS_DIR_NAME

_LISTED_NAME = "earlier-journals.sealed"
_LIST_PURPOSE = b"genomi earlier journals list"
_NONCE_BYTES = 12
_GUARD = threading.Lock()


def list_key_id() -> str:
    """The id of the key that seals this data root's list. A keyring is shared by every data root of one user."""
    return "earlier-journals-list-" + hashlib.sha256(os.path.realpath(genomi_data_root()).encode("utf-8")).hexdigest()[:16]


def _listed_path() -> Path:
    return genomi_data_root() / JOURNALS_DIR_NAME / _LISTED_NAME


def _waiting() -> list[Path] | None:
    """The listed journals still to seal, or nothing before the listing on this computer."""
    found = find_key(list_key_id())
    if found is None:
        return None
    try:
        sealed = base64.b64decode(_listed_path().read_bytes(), validate=True)
        opened = AESGCM(found[0]).decrypt(sealed[:_NONCE_BYTES], sealed[_NONCE_BYTES:], _LIST_PURPOSE)
        return [Path(path) for path in json.loads(opened)["waiting"]]
    except (OSError, InvalidTag, binascii.Error, ValueError, KeyError, TypeError):
        return []


def _keep_waiting(waiting: list[Path]) -> None:
    found = find_key(list_key_id())
    if found is None:
        try:
            found = create_key(list_key_id())[1:]
        except FileExistsError:  # Another process listed at the same moment.
            found = find_key(list_key_id())
            if found is None:
                raise
    nonce = os.urandom(_NONCE_BYTES)
    listed = json.dumps({"waiting": [str(path) for path in waiting]}).encode("utf-8")
    sealed = nonce + AESGCM(found[0]).encrypt(nonce, listed, _LIST_PURPOSE)
    atomic_write_private_text(_listed_path(), base64.b64encode(sealed).decode("ascii"), private_root=genomi_data_root())


def _earlier_journals() -> list[Path]:
    root = genomi_data_root()
    session = runtime_context.context_path().parent / JOURNAL_DB_NAME
    found = sorted({
        *root.glob(f"{SESSIONS_DIR_NAME}/*/{JOURNAL_DB_NAME}"),
        *root.glob(f"{JOURNALS_DIR_NAME}/projects/*/{JOURNAL_DB_NAME}"),
        *([session] if session.is_file() else []),
        *(
            Path(str(genome["project_dir"])) / JOURNAL_DB_NAME
            for genome in load_registry().get("agis", {}).values()
            if isinstance(genome, dict) and genome.get("project_dir")
        ),
    })
    # Sealing began with the listing. Where a sealed journal already exists the listing was done,
    # whatever became of its record, so a plain file found now is not an earlier journal.
    return [] if any(is_sealed(path) for path in found) else found


def list_earlier_journals_once() -> None:
    """Before the first journal is used on this computer, seal the ones an earlier Genomi left."""
    if find_key(list_key_id()) is None:
        seal_earlier_journals()


def seal_listed_journal(path: Path) -> None:
    """Seal this journal now if it is a listed earlier journal still waiting."""
    named = [listed for listed in _waiting() or [] if listed == path or _same_file(listed, path)]
    if named:
        _seal(named, first_listing=False)


def seal_earlier_journals() -> JsonObject:
    waiting = _waiting()
    return _seal(_earlier_journals() if waiting is None else waiting, first_listing=waiting is None)


def _seal(tried: list[Path], *, first_listing: bool) -> JsonObject:
    sealed = not_sealed = 0
    left_waiting: list[Path] = []
    for path in tried:
        if not path.parent.is_dir():
            left_waiting.append(path)  # Its folder is not here now, as on a drive that is not attached.
            continue
        try:
            sealed += seal_plain_sqlite(path, lock_timeout_seconds=LONG_WRITE_BUSY_TIMEOUT_SECONDS)
        except sqlite3.OperationalError:
            left_waiting.append(path)
            not_sealed += 1
        except sqlite3.DatabaseError:
            not_sealed += 1  # Not a database, so never a journal: it is not tried again.
        except (SealedStoreError, OSError, ValueError):
            left_waiting.append(path)
            not_sealed += 1
    # No journal is held while the list is rewritten, and the list keeps what was not tried here.
    with _GUARD:
        listed = [] if first_listing else _waiting() or []
        still_waiting = [path for path in listed if path not in tried] + left_waiting
        _keep_waiting(still_waiting)
    return {
        "status": "partial" if not_sealed else "completed",
        "sealed_journal_count": sealed,
        "not_sealed_journal_count": not_sealed,
        "waiting_for_folder_count": sum(1 for path in still_waiting if not path.parent.is_dir()),
    }


def _same_file(one: Path, other: Path) -> bool:
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False
