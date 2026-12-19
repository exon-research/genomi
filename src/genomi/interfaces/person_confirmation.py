"""Put an approval to the person through the host's own prompt.

A host that offers its user a prompt of its own shows Genomi's question to the
person, and the agent cannot answer it. With such a host, a call that opens a
genome to the chat or releases a held public lookup goes ahead only after the
person accepts. A host without a prompt leaves the approval on the agent's
word, as stated in ``approved_by_user``.
"""

from __future__ import annotations

import json
import os
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from ..operations import OperationError
from ..runtime import background_jobs
from ..runtime import context as runtime_context
from ..runtime.context.agi_access import access_target, agi_access_approved, agi_access_status
from ..runtime.context.agi_registry import find_agi_by_intake_source
from ..runtime.context.privacy_activity import APPROVAL_CONFIRMED_BY_PERSON, record_privacy_event

JsonObject = dict[str, Any]
APPROVAL_OPERATION = "active_genome_index.approve_access"
# Calls that open a genome to the chat because they name its file, with the parameter that names it.
_FILE_OPERATIONS = {
    "genomi.parse_source": ("source", "read the genome file"),
    "active_genome_index.assign_user_genome": ("source", "read the genome file"),
    "active_genome_index.restore_backup": ("backup", "restore and read the genome backup"),
    "active_genome_index.restore_transfer": ("backup", "restore and read the genome backup"),
}
_METHOD_NOT_FOUND = -32601
_SHOWN_NAME_LENGTH = 80
_SHOWN_FOLDER_LENGTH = 120
_SHOWN_ITEMS = 8
_SHOWN_PARAMS_LENGTH = 300


@dataclass(frozen=True)
class Accepted:
    """What the person accepted, and the file it opened when it named one."""

    subject: str
    file_call: tuple[str, str] | None = None


class StdioPeer:
    """The host on the other end of stdio: its requests, and Genomi's questions to its user."""

    def __init__(self, lines: Iterable[str], out: TextIO) -> None:
        self._lines = iter(lines)
        self._out = out
        self._set_aside: deque[str] = deque()
        self._asked = 0
        self.asks_person = False
        # Accepted file calls whose work is still running in the background, by its job.
        self.running: dict[tuple[str, str], str] = {}

    def __iter__(self) -> Iterator[str]:
        while True:
            if self._set_aside:
                yield self._set_aside.popleft()
                continue
            try:
                yield next(self._lines)
            except StopIteration:
                return

    def ask_person(self, message: str) -> str:
        """The person's answer: accept, decline, cancel, or no_prompt when the host has none."""
        self._asked += 1
        asked_id = f"genomi-ask-{self._asked}"
        question = {
            "jsonrpc": "2.0", "id": asked_id, "method": "elicitation/create",
            "params": {"message": message, "requestedSchema": {"type": "object", "properties": {}}},
        }
        self._out.write(json.dumps(question, separators=(",", ":")) + "\n")
        self._out.flush()
        for line in self._lines:
            try:
                reply = json.loads(line)
            except (json.JSONDecodeError, RecursionError):
                reply = None
            if not isinstance(reply, dict) or reply.get("id") != asked_id or "method" in reply:
                # Another request from the host; it is served after this answer.
                self._set_aside.append(line)
                continue
            result = reply.get("result")
            action = result.get("action") if isinstance(result, dict) else None
            if action in ("accept", "decline"):
                return action
            error = reply.get("error")
            if isinstance(error, dict) and error.get("code") == _METHOD_NOT_FOUND:
                # The host said it offers a prompt and has none after all.
                self.asks_person = False
                return "no_prompt"
            # A prompt that timed out, failed or was dismissed is an approval the person did not give.
            return "cancel"
        return "cancel"


def confirm_with_person(peer: StdioPeer | None, name: str, arguments: JsonObject) -> Accepted | None:
    """Before a genome is opened or a held lookup released, ask the person where the host can show the question."""
    if peer is None or not peer.asks_person:
        return None
    params = arguments
    if name == "genomi.invoke":
        name, params = arguments.get("tool"), arguments.get("params", {})
    if not isinstance(name, str) or not isinstance(params, dict):
        return None
    asked = _approval_question(params) if name == APPROVAL_OPERATION else _file_question(peer, name, params)
    if asked is None:
        return None
    accepted, message = asked
    answer = peer.ask_person(message)
    if answer == "no_prompt":
        return None
    if answer != "accept":
        code = "approval_declined_by_person" if answer == "decline" else "approval_not_answered_by_person"
        raise OperationError(
            code, "The person did not accept this approval in the host's prompt.", details={"asked": accepted.subject},
        )
    return accepted


def settle_confirmation(peer: StdioPeer | None, accepted: Accepted | None, presented: JsonObject) -> None:
    """Once the accepted call has gone through, list the person's acceptance."""
    if peer is None or accepted is None:
        return
    record_privacy_event(APPROVAL_CONFIRMED_BY_PERSON, asked=accepted.subject)
    job_id = presented.get("job_id")
    if accepted.file_call and presented.get("status") == "in_progress" and isinstance(job_id, str) and job_id:
        # The same call may be sent again while its work runs; the person is not asked twice for one run.
        peer.running[accepted.file_call] = job_id


def _file_question(peer: StdioPeer, name: str, params: JsonObject) -> tuple[Accepted, str] | None:
    named = _FILE_OPERATIONS.get(name)
    file = params.get(named[0]) if named else None
    if not named or not isinstance(file, str) or not file.strip():
        return None
    if name.startswith("active_genome_index.restore") and params.get("confirmed_by_user") is not True:
        return None
    if name == "active_genome_index.assign_user_genome" and params.get("set_active") is False:
        return None
    path = Path(os.path.realpath(os.path.expanduser(file)))
    file_call = (name, str(path))
    job_id = peer.running.get(file_call)
    if job_id is not None:
        try:
            if background_jobs.read_job(job_id=job_id).get("status") in background_jobs.ACTIVE_STATUSES:
                return None
        except (OSError, ValueError, KeyError):
            pass
        del peer.running[file_call]
    if named[0] == "source":
        try:
            known = find_agi_by_intake_source(file)
        except (OSError, ValueError, KeyError):
            known = None
        if isinstance(known, dict) and known.get("agi_id") and agi_access_approved(str(known["agi_id"])):
            return None  # This chat already reads the genome this file was parsed into.
    return (
        Accepted("genome_file", file_call),
        f"Genomi: let this chat {named[1]} {_shown(path.name)} in {_folder(path.parent)}?",
    )


def _approval_question(params: JsonObject) -> tuple[Accepted, str] | None:
    if params.get("approved_by_user") is not True:
        return None
    held = params.get("public_lookup_request_sha256")
    if held not in (None, ""):
        lookups = (runtime_context.load_context().get("session_limits") or {}).get("public_lookups")
        request = lookups["pending"].get(held) if isinstance(lookups, dict) and isinstance(held, str) else None
        if not isinstance(request, dict):
            return None
        sources = ", ".join(_shown(source) for source in request.get("sources") or [])
        sent = json.dumps(request.get("params"), sort_keys=True, default=str)
        if len(sent) > _SHOWN_PARAMS_LENGTH:
            sent = sent[:_SHOWN_PARAMS_LENGTH] + " …"
        return Accepted("public_lookup"), (
            f"Genomi: send one lookup ({_shown(request.get('operation'))}) to {sources or 'a public source'} "
            f"while your genome is open in this chat? It sends: {_printable(sent)}"
        )
    names = {name: params.get(name) for name in ("agi_id", "source", "user_id", "nickname")}
    if any(value is not None and not isinstance(value, str) for value in names.values()):
        return None
    limits = agi_access_status(None)
    targets = params.get("read_targets")
    holds_lookups = params.get("confirm_public_lookups") is True
    target = access_target(**names)
    if target is None:
        if any(names.values()) or isinstance(targets, dict) or not holds_lookups:
            return None  # Nothing to approve: the call itself reports the missing genome.
        return Accepted("public_lookups_held"), "Genomi: put each public lookup from this chat to you before it is sent?"
    # The genome is named from Genomi's own record of it, never from what the call says.
    known = [_shown(target[name]) for name in ("source_file_name", "source_format") if target.get(name)]
    added = str(target.get("created_at") or "")[:10]
    described = ", ".join([*known, *([f"added {added}"] if added else []), f"id {target['agi_id'][-12:]}"])
    narrowed = []
    if isinstance(targets, dict):
        narrowed = [
            f"{kind} {', '.join(_shown(item) for item in items[:_SHOWN_ITEMS])}"
            + (f" and {len(items) - _SHOWN_ITEMS} more" if len(items) > _SHOWN_ITEMS else "")
            for kind, items in (("genes", targets.get("genes")), ("variants", targets.get("rsids")))
            if isinstance(items, list) and items
        ]
        alleles = targets.get("alleles")
        if isinstance(alleles, list) and alleles:
            narrowed.append(f"{len(alleles)} named allele(s)")
    if narrowed:
        message = f"Genomi: let this chat read part of the genome ({described})? Only: " + "; ".join(narrowed) + "."
    else:
        message = f"Genomi: let this chat read the whole genome ({described})?"
    if holds_lookups:
        message += " Each public lookup will be put to you first."
    # An approval states the chat's limits afresh, so the person is told which of theirs it ends.
    lifted = [
        *(["reading only the genes and variants you named"] if limits.get("read_targets") and not narrowed else []),
        *(["asking you before each public lookup"] if limits.get("public_lookups") and not holds_lookups else []),
    ]
    if lifted:
        message += " This ends: " + "; ".join(lifted) + "."
    return Accepted("genome_access"), message


def _printable(text: str) -> str:
    return " ".join("".join(char if char.isprintable() else " " for char in text).split())


def _folder(path: Path) -> str:
    """A folder with its last part always in view: the end of a long path says where the file is."""
    text = _printable(str(path))
    return text if len(text) <= _SHOWN_FOLDER_LENGTH else "…" + text[-_SHOWN_FOLDER_LENGTH:]


def _shown(value: object) -> str:
    return _printable(str(value))[:_SHOWN_NAME_LENGTH]
