"""The calls Genomi completed in this chat.

Each receipt identifies a query (including any immutable genome revision)
and its result by digest. A private variant lookup may also identify the
ClinVar evidence it returned. The record holds only digests.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import NamedTuple

from ..private_storage import open_private_binary_append
from .normalize import JsonObject
from .storage import context_authority_lock, context_path, load_context

# Envelope states of a call that did not look: nothing it returned is a finding.
_NOT_A_FINDING = frozenset({"not_assessed", "blocked_missing_library", "materialization_incomplete"})
_MOST_BYTES = 4 * 1_048_576
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8", "surrogatepass")
    ).hexdigest()


class AgiCallScope(NamedTuple):
    agi_id: str
    agi_snapshot_id: str
    read_targets_digest: str | None = None


def approved_call_scope() -> AgiCallScope | None:
    """A private result belongs to one immutable revision of an approved genome."""
    return approved_call_scope_and_record()[0]


def approved_call_scope_and_record() -> tuple[AgiCallScope | None, JsonObject | None]:
    """Read the approved revision and its target limits in one authority snapshot."""
    from . import active_accessible_agi_record
    from .agi_access import session_read_targets

    with context_authority_lock():
        context = load_context()
        approved = active_accessible_agi_record(context)
    if not approved or not approved.get("agi_id") or not approved.get("agi_snapshot_id"):
        return None, None
    targets = session_read_targets(context=context)
    scope = AgiCallScope(
        str(approved["agi_id"]), str(approved["agi_snapshot_id"]), _sha256(targets) if targets else None
    )
    return scope, approved


def call_sha256(operation: str, params: object, agi: AgiCallScope | None = None) -> str:
    """A parameter given as null is not given. Public receipts have no genome fields."""
    given = {key: value for key, value in params.items() if value is not None} if isinstance(params, dict) else {}
    # A private lookup under a different set of approved targets is a different read.
    scope = {k: v for k, v in agi._asdict().items() if v is not None} if agi else {}
    return _sha256({"operation": operation, "params": given, **scope})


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


def _valid_clinvar_digest(operation: str, agi: AgiCallScope | None, digest: object) -> bool:
    return (
        operation == "variant.resolve" and agi is not None
        and isinstance(digest, str) and _DIGEST.fullmatch(digest) is not None
    )


def record_completed_call(
    operation: str, params: object, result: object, *, agi: AgiCallScope | None,
    clinvar_digest: str | None = None, root: str | Path | None = None,
) -> None:
    """Keep the digests of a call that returned evidence. A call's outcome never depends on this record."""
    try:
        if not returned_evidence(result):
            return
        receipt = f"{call_sha256(operation, params, agi)} {_sha256(result)}"
        if _valid_clinvar_digest(operation, agi, clinvar_digest):
            receipt += f" {clinvar_digest}"
        line = (receipt + "\n").encode("ascii")
        path = _path(root)
        with context_authority_lock(root):
            with open_private_binary_append(path) as handle:
                handle.write(line)
            if path.stat().st_size > _MOST_BYTES:
                # Receipts vary in length. Keep complete lines in the later half.
                with path.open("rb") as handle:
                    handle.seek(-(_MOST_BYTES // 2 + 1), os.SEEK_END)
                    handle.readline()
                    kept = handle.read() or line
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
    clinvar_digest: str | None = None


def latest_completed_call(
    operation: str, params: object, *, root: str | Path | None = None
) -> CompletedCall | None:
    """Use chronological order when the same query has both public and genome results."""
    try:
        approved = approved_call_scope()
        wanted = {call_sha256(operation, params, scope): scope
                  for scope in ((approved, None) if approved else (None,))}
        lines = _path(root).read_bytes().decode("ascii", errors="replace").split("\n")
    except (OSError, TypeError, ValueError, RecursionError):
        return None
    # A partial final line could be missing a ClinVar digest.
    for line in reversed(lines[:-1]):
        recorded = line.split(" ")
        if len(recorded) not in (2, 3) or recorded[0] not in wanted:
            continue
        query, result, *extra = recorded
        scope = wanted[query]
        if not _DIGEST.fullmatch(result) or (extra and not _valid_clinvar_digest(operation, scope, extra[0])):
            continue
        return CompletedCall(scope, query, result, *extra)
    return None
