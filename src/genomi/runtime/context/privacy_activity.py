"""What the person approved and which public lookups Genomi ran, on this computer.

One line per event: when, in which chat, what kind, and the names involved.
A lookup is kept as its operation, the sources it may reach and what became
of the call. Nothing of a request or of a result is kept, and no digest of
one: a request is a few short names, which a digest would give away. A limit
on genome reads is kept as how many targets it named, not which.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from ..paths import genomi_data_root
from ..private_storage import open_private_binary_append
from .normalize import JsonObject
from .storage import context_authority_lock, context_scope

GENOME_ACCESS_APPROVED = "genome_access_approved"
GENOME_ACCESS_REVOKED = "genome_access_revoked"
PUBLIC_LOOKUP_APPROVED = "public_lookup_approved"
PUBLIC_LOOKUPS_HELD = "public_lookups_held_for_approval"
PUBLIC_LOOKUP_RUN = "public_lookup_run"
PUBLIC_LOOKUP_FAILED = "public_lookup_failed"
APPROVAL_CONFIRMED_BY_PERSON = "approval_confirmed_by_person"
MOST_LISTED = 500

_FILE_NAME = "privacy_activity.jsonl"
_MOST_BYTES = 4 * 1_048_576


def _path(root: str | Path | None) -> Path:
    return genomi_data_root(root) / _FILE_NAME


def _chat(root: str | Path | None) -> str:
    return hashlib.sha256(str(context_scope(root).get("id") or "").encode("utf-8")).hexdigest()[:16]


_STAGED = "_privacy_events_to_record"


def stage_privacy_event(context: JsonObject, kind: str, **names: object) -> None:
    """Note an event on a chat's context. It is kept when that context is saved, and not if the save fails."""
    context.setdefault(_STAGED, []).append({"kind": kind, **names})


def take_staged_privacy_events(context: JsonObject) -> list[JsonObject]:
    staged = context.pop(_STAGED, [])
    return staged if isinstance(staged, list) else []


def stamp_staged_privacy_events(staged: list[JsonObject], root: str | Path | None) -> list[JsonObject]:
    """Say when and in which chat each event happened, so that whoever completes the save records it as it was."""
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return [{"at": at, "chat": _chat(root), **event} for event in staged]


def record_staged_privacy_events(staged: list[JsonObject], root: str | Path | None) -> None:
    for event in staged:
        if isinstance(event, dict) and isinstance(event.get("kind"), str):
            record_privacy_event(root=root, **event)


def record_privacy_event(
    kind: str, *, root: str | Path | None = None, at: str | None = None, chat: str | None = None, **names: object
) -> None:
    """Keep one event. What a person approves or a lookup returns never depends on this record."""
    try:
        event = {
            "at": at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "chat": chat or _chat(root),
            "kind": kind,
            **{name: value for name, value in names.items() if value is not None},
        }
        line = (json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        path = _path(root)
        with context_authority_lock(root):
            with open_private_binary_append(path, private_root=genomi_data_root(root)) as handle:
                handle.write(line)
            if path.stat().st_size > _MOST_BYTES:
                # Keep the later half, from the start of a line.
                kept = path.read_bytes()[-_MOST_BYTES // 2:]
                later_half = path.with_name(path.name + ".later_half")
                later_half.unlink(missing_ok=True)
                with open_private_binary_append(later_half, private_root=genomi_data_root(root)) as handle:
                    handle.write(kept[kept.find(b"\n") + 1:])
                os.replace(later_half, path)
    except (OSError, TypeError, ValueError, RecursionError):
        return


def list_privacy_activity(*, limit: int = 50, root: str | Path | None = None) -> JsonObject:
    """The latest events, newest first, each marked when it belongs to this chat."""
    try:
        lines = _path(root).read_bytes().splitlines()
    except OSError:
        lines = []
    this_chat = _chat(root)
    events: list[JsonObject] = []
    for line in reversed(lines):
        if len(events) == limit:
            break
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and isinstance(event.get("kind"), str):
            events.append({**{name: value for name, value in event.items() if name != "chat"},
                           "in_this_chat": event.get("chat") == this_chat})
    return {"status": "completed", "privacy_activity": events, "events_kept": len(lines)}
