"""Evidence links: how they are stored, and which a session may read back."""

from __future__ import annotations

import re
import sqlite3
from collections import Counter

from ....runtime import context as runtime_context
from ....runtime.context.session_calls import approved_call_scope
from ._constants import (
    PRIVATE_OPERATION_PREFIXES,
    PRIVATE_OPERATIONS,
    PRIVATE_PAYLOAD_KEYS,
    PRIVATE_SCOPE_MARKERS,
    JournalError,
    JsonObject,
)
from ._origin import CALL_DIGEST_FIELDS, identifies_genomi_result, is_genomi_operation
from ._values import (
    _drop_none,
    _json_dumps,
    _json_loads,
    _new_id,
    _optional_text,
    _required_text,
)


class JournalReadAccess:
    """Bind a notebook read to the same genome revision and allowed targets through delivery."""

    def __init__(self) -> None:
        with runtime_context.context_authority_lock():
            self._scope = approved_call_scope()
            self.agi_record = (
                runtime_context.active_accessible_agi_record()
                if self._scope is not None and self._scope.read_targets_digest is None
                else None
            )

    def require_current(self) -> None:
        with runtime_context.context_authority_lock():
            if self._scope != approved_call_scope():
                raise JournalError(
                    "active_genome_index_snapshot_changed",
                    "Genome approval changed during this journal read.",
                )


def _insert_link(connection: sqlite3.Connection, entry_id: str, link: JsonObject, now: str) -> None:
    if link.get("read_agi_snapshot_id"):
        scope = (link["read_agi_id"], link["read_agi_snapshot_id"], link.get("read_targets_digest"))
        if scope != approved_call_scope():
            raise JournalError(
                "active_genome_index_snapshot_changed",
                "The approved genome revision changed while recording this result.",
            )
    link_id = _new_id("link")
    connection.execute(
        """
        insert into journal_evidence_links(
          link_id, entry_id, operation, evidence_id, finding_id, coverage_state,
          input_digest, output_digest, source_url, linked_payload_json, created_at
        )
        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            link_id,
            entry_id,
            link["operation"],
            link.get("evidence_id"),
            link.get("finding_id"),
            link.get("coverage_state"),
            link.get("input_digest"),
            link.get("output_digest"),
            link.get("source_url"),
            _json_dumps(link.get("linked_payload") or {}),
            now,
        ),
    )
    if _is_private_evidence_link(link):
        # Evidence about a genome is shown again only while that genome is the approved one.
        genome = link.get("read_agi_id") or (runtime_context.active_accessible_agi_record() or {}).get("agi_id")
        connection.execute("insert into journal_link_genomes(link_id, agi_id) values (?, ?)", (link_id, str(genome)))
        # The call belongs to the session that ran it. In either notebook a
        # later attachment may concern a different revision than the entry.
        if link.get("read_agi_snapshot_id"):
            connection.execute(
                "insert into journal_session_link_snapshots(link_id, agi_snapshot_id) values (?, ?)",
                (link_id, link["read_agi_snapshot_id"]),
            )
            if link.get("clinvar_digest"):
                connection.execute(
                    "insert into journal_link_clinvar(link_id, clinvar_digest) values (?, ?)",
                    (link_id, link["clinvar_digest"]),
                )


def _link_response(link: JsonObject, *, include_private_evidence: bool) -> JsonObject:
    payload = _json_loads(link.get("linked_payload_json"), {})
    response = {
        "link_id": link["link_id"],
        "entry_id": link["entry_id"],
        "operation": link["operation"],
        "evidence_id": link.get("evidence_id"),
        "finding_id": link.get("finding_id"),
        "coverage_state": link.get("coverage_state"),
        "input_digest": link.get("input_digest"),
        "output_digest": link.get("output_digest"),
        "source_url": link.get("source_url"),
        "linked_payload": payload,
        "created_at": link["created_at"],
        # A completed call that read no genome says so: what it returned is public evidence.
        **(
            ({} if link.get("agi_id") else {"genome_not_read": True})
            if identifies_genomi_result(link)
            else {"host_supplied": True}
        ),
    }
    if (link.get("agi_id") or _is_private_evidence_link(response)) and not include_private_evidence:
        return {
            "link_id": link["link_id"],
            "entry_id": link["entry_id"],
            "operation": link["operation"],
            "private_evidence_omitted": True,
            "created_at": link["created_at"],
            **({"host_supplied": True} if response.get("host_supplied") else {}),
        }
    return _drop_none(response)


# The link fields a host writes in words. An operation name and an address have their own shape.
LINK_WORDED_FIELDS = ("evidence_id", "finding_id", "coverage_state", "linked_payload")
_DECLARED_SCOPE_FIELDS = ("privacy_scope", "evidence_scope")
_LINK_FIELDS = (
    "operation", "params", "evidence_id", "finding_id", "coverage_state", "source_url", "linked_payload",
    *_DECLARED_SCOPE_FIELDS,
)
OPERATION_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")
SOURCE_URL = re.compile(r"https?://[^\s<>\"']{1,2000}")


def _normalize_link(link: JsonObject) -> JsonObject:
    if not isinstance(link, dict):
        raise JournalError("invalid_params", "Evidence links must be objects.")
    if any(link.get(field) is not None for field in CALL_DIGEST_FIELDS):
        raise JournalError(
            "invalid_params",
            "The journal writes input_digest and output_digest itself. Give the call's params on the link instead.",
        )
    unknown = sorted(str(key) for key in link if key not in _LINK_FIELDS)
    if unknown:
        raise JournalError(
            "invalid_params", f"An evidence link holds {', '.join(_LINK_FIELDS)}. Put anything else in linked_payload."
        )
    operation = _required_text(link.get("operation"), "operation")
    if not OPERATION_NAME.fullmatch(operation):
        raise JournalError("invalid_params", "An evidence link's operation is an operation name.")
    source_url = _optional_text(link.get("source_url"))
    if source_url is not None and not SOURCE_URL.fullmatch(source_url):
        raise JournalError("invalid_params", "An evidence link's source_url is an http or https address.")
    linked_payload = link.get("linked_payload")
    if linked_payload is not None and not isinstance(linked_payload, dict):
        raise JournalError("invalid_params", "An evidence link's linked_payload is an object.")
    payload: JsonObject = {
        **(linked_payload or {}),
        **{field: link[field] for field in _DECLARED_SCOPE_FIELDS if link.get(field) is not None},
    }
    matched: JsonObject = {}
    params = link.get("params")
    if params is not None:
        if not isinstance(params, dict):
            raise JournalError("invalid_params", "An evidence link's params are the parameters object of the call.")
        payload["params"] = params
        if is_genomi_operation(operation):
            matched = _completed_call(operation, params)
    return _drop_none(
        {
            "operation": operation,
            "evidence_id": _optional_text(link.get("evidence_id")),
            "finding_id": _optional_text(link.get("finding_id")),
            "coverage_state": _optional_text(link.get("coverage_state")),
            **matched,
            "source_url": source_url,
            "linked_payload": payload,
        }
    )


def _completed_call(operation: str, params: JsonObject) -> JsonObject:
    """The digests of the call this chat completed, for the genome it may read or for no genome."""
    from ....runtime.context.session_calls import latest_completed_call

    receipt = latest_completed_call(operation, params)
    if receipt:
        return _drop_none({
            "input_digest": receipt.input_digest,
            "output_digest": receipt.output_digest,
            "clinvar_digest": receipt.clinvar_digest,
            "read_targets_digest": receipt.agi.read_targets_digest if receipt.agi else None,
            "read_agi_id": receipt.agi.agi_id if receipt.agi else None,
            "read_agi_snapshot_id": receipt.agi.agi_snapshot_id if receipt.agi else None,
        })
    raise JournalError(
        "evidence_link_call_not_completed_in_this_session",
        "No call of this operation with these params has returned evidence in this chat for the genome it may read.",
        details={
            "operation": operation,
            "next_actions": [{"action": "call_the_operation_then_link_it_with_the_same_params", "operation": operation}],
        },
    )


def _assert_links_allowed(scope: str, links: list[JsonObject]) -> None:
    private_links = [link for link in links if _is_private_evidence_link(link)]
    if not private_links:
        return
    if scope == "project":
        raise JournalError("private_evidence_not_allowed", "Project journals cannot store private/sample evidence links in v1.")
    if not runtime_context.agi_access_approved():
        raise JournalError(
            "active_genome_index_approval_required",
            "Explicit Active Genome Index access approval is required before linking private/sample evidence.",
        )


def _is_private_evidence_link(link: JsonObject) -> bool:
    if link.get("read_agi_id"):
        return True
    operation = str(link.get("operation") or "").lower()
    if operation in PRIVATE_OPERATIONS or any(operation.startswith(prefix) for prefix in PRIVATE_OPERATION_PREFIXES):
        return True
    payload = link.get("linked_payload") if isinstance(link.get("linked_payload"), dict) else {}
    for key in ("privacy_scope", "evidence_scope", "scope", "data_scope", "source_scope"):
        value = str(link.get(key) or payload.get(key) or "").strip().lower()
        if value in PRIVATE_SCOPE_MARKERS:
            return True
    if any(key in payload for key in PRIVATE_PAYLOAD_KEYS):
        return True
    return _contains_private_marker(payload)


def _contains_private_marker(value: object) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in PRIVATE_PAYLOAD_KEYS:
                return True
            if _contains_private_marker(item):
                return True
        return False
    if isinstance(value, list):
        return any(_contains_private_marker(item) for item in value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        return lowered in PRIVATE_SCOPE_MARKERS
    return False


def _most_used_evidence_sources(entries: list[JsonObject], limit: int) -> list[JsonObject]:
    counter: Counter[str] = Counter()
    labels: dict[str, JsonObject] = {}
    for entry in entries:
        for link in entry.get("evidence_links") or []:
            if link.get("private_evidence_omitted"):
                continue
            if link.get("source_url"):
                key = f"url:{link['source_url']}"
                labels[key] = {"source_type": "source_url", "source": link["source_url"]}
            else:
                key = f"operation:{link.get('operation')}"
                labels[key] = {
                    "source_type": "host_supplied_operation" if link.get("host_supplied") else "operation",
                    "source": link.get("operation"),
                }
            counter[key] += 1
    return [{**labels[key], "count": count} for key, count in counter.most_common(limit)]
