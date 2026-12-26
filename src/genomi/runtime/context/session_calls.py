"""The calls Genomi completed in this chat.

Each call that returned evidence is kept as two digests: one of the operation,
its parameters and the immutable genome revision it read, one of the result. Nothing of the call
itself is kept. The journal reads this to tell a result Genomi produced in
this chat from one a host only names.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import NamedTuple

from ..private_storage import open_private_binary_append
from .storage import context_authority_lock, context_path

# Envelope states of a call that did not look: nothing it returned is a finding.
_NOT_A_FINDING = frozenset({"not_assessed", "blocked_missing_library", "materialization_incomplete"})
_MOST_BYTES = 4 * 1_048_576
_LINE_BYTES = 130


def _sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8", "surrogatepass")
    ).hexdigest()


class AgiCallScope(NamedTuple):
    agi_id: str
    agi_snapshot_id: str


def approved_call_scope() -> AgiCallScope | None:
    """A private result belongs to one immutable revision of an approved genome."""
    from .agi_access import active_accessible_agi_record

    approved = active_accessible_agi_record()
    if not approved or not approved.get("agi_id") or not approved.get("agi_snapshot_id"):
        return None
    return AgiCallScope(str(approved["agi_id"]), str(approved["agi_snapshot_id"]))


def call_sha256(operation: str, params: object, agi: AgiCallScope | None = None) -> str:
    """A parameter given as null is not given. Public receipts have no genome fields."""
    given = {key: value for key, value in params.items() if value is not None} if isinstance(params, dict) else {}
    return _sha256({"operation": operation, "params": given, **(agi._asdict() if agi else {})})


def _path(root: str | Path | None) -> Path:
    # Named for the chat's own context file, so chats whose context files share a folder keep separate records.
    context = context_path(root)
    return context.with_name(context.name + ".completed_calls")


def returned_evidence(result: object) -> bool:
    """Whether a result is what the operation found in the scope it looked in, an empty finding included."""
    if not isinstance(result, dict):
        return False
    envelope = result.get("evidence_envelope")
    if isinstance(envelope, dict) and envelope.get("finding_state") is not None:
        return envelope["finding_state"] not in _NOT_A_FINDING
    return result.get("status") in (None, "completed")


def record_completed_call(
    operation: str, params: object, result: object, *, agi: AgiCallScope | None, root: str | Path | None = None
) -> None:
    """Keep the digests of a call that returned evidence. A call's outcome never depends on this record."""
    try:
        if not returned_evidence(result):
            return
        line = f"{call_sha256(operation, params, agi)} {_sha256(result)}\n".encode("ascii")
        path = _path(root)
        with context_authority_lock(root):
            with open_private_binary_append(path) as handle:
                handle.write(line)
            if path.stat().st_size > _MOST_BYTES:
                # Keep the later half: a chat's recent calls are the ones its notes link.
                kept = path.read_bytes()[-(_MOST_BYTES // 2 // _LINE_BYTES) * _LINE_BYTES:]
                later_half = path.with_name(path.name + ".later_half")
                later_half.unlink(missing_ok=True)
                with open_private_binary_append(later_half) as handle:
                    handle.write(kept)
                os.replace(later_half, path)
    except (OSError, TypeError, ValueError, RecursionError):
        return


class CompletedCall(NamedTuple):
    agi: AgiCallScope | None
    input_digest: str
    output_digest: str


def latest_completed_call(
    operation: str, params: object, *, root: str | Path | None = None
) -> CompletedCall | None:
    """Use chronological order when the same query has both public and genome results."""
    try:
        approved = approved_call_scope()
        wanted = {call_sha256(operation, params, scope).encode("ascii"): scope
                  for scope in ((approved, None) if approved else (None,))}
        lines = _path(root).read_bytes().splitlines()
    except (OSError, TypeError, ValueError, RecursionError):
        return None
    for line in reversed(lines):
        recorded = line.split()
        if len(recorded) != 2 or recorded[0] not in wanted:
            continue
        query, result = recorded
        if len(result) == 64 and all(c in b"0123456789abcdef" for c in result):
            return CompletedCall(wanted[query], query.decode("ascii"), result.decode("ascii"))
    return None
