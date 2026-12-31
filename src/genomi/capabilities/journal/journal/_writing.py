"""Writing to a journal: a new entry, an amendment, a revision."""

from __future__ import annotations

import hashlib

from ....runtime.context import context_authority_lock
from ._clinical_wording import check_entry_wording
from ._clinician_question import check_clinician_question
from ._constants import (
    CLAIM_LIKE_ENTRY_TYPES,
    JournalError,
    JsonObject,
)
from ._entries import (
    _hydrate_entry,
)
from ._links import (
    LINK_WORDED_FIELDS,
    JournalReadAccess,
    _assert_links_allowed,
    _insert_link,
    _normalize_link,
)
from ._origin import identifies_genomi_result
from ._snapshots import clinvar_reviewer, record_genome_snapshot
from ._standing import (
    changes_from_superseded,
    cited_entry_terms,
    rest_on_genomi_evidence,
    entry_recorded_under_key,
    normalize_cited_entry_ids,
    record_citations,
    record_entry_key,
    record_supersession,
)
from ._store import (
    _approved_genome,
    _connect,
    _current_agi_snapshots,
    _ensure_notebook,
    _init_schema,
    _locate_entry,
    _notebook_for_entry,
    _public_notebook,
    journal_db_path,
)
from ._values import (
    _assert_entry_type_allowed,
    _json_dumps,
    _new_id,
    _normalize_decision_status,
    _normalize_tags,
    _normalize_target,
    _now,
    _optional_text,
    _required_text,
    _validate_amendment_type,
    _validate_entry_type,
    _validate_scope,
    written_text,
)


# One write stays small enough to be read and stored while the journal is locked for it.
MAX_ENTRY_TEXT_CHARS = 100_000


def append_entry(
    *,
    scope: str | None = None,
    entry_type: str | None = None,
    content: str | None = None,
    title: str | None = None,
    tags: object = None,
    target: object = None,
    evidence_links: list[JsonObject] | None = None,
    decision_status: str | None = None,
    created_by: str | None = None,
    entry_id: str | None = None,
    amendment_type: str | None = None,
    rationale: str | None = None,
    cited_entry_ids: object = None,
    supersedes_entry_id: str | None = None,
    deduplication_key: str | None = None,
) -> JsonObject:
    written = sum(len(text) for text in written_text(
        [content, title, tags, target, created_by, rationale, evidence_links, deduplication_key, cited_entry_ids, entry_id]
    ))
    if written > MAX_ENTRY_TEXT_CHARS:
        raise JournalError(
            "entry_text_too_long", f"One journal write holds at most {MAX_ENTRY_TEXT_CHARS} characters of text.",
            details={"characters": written, "most_characters": MAX_ENTRY_TEXT_CHARS},
        )
    try:
        "".join(
            written_text([content, title, tags, target, created_by, rationale, evidence_links, deduplication_key])
        ).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise JournalError("invalid_params", "A journal write holds text that can be stored as Unicode.") from exc
    normalized_links = [_normalize_link(link) for link in (evidence_links or [])]
    cited = normalize_cited_entry_ids(cited_entry_ids)
    superseded_entry_id = _optional_text(supersedes_entry_id)
    key = _optional_text(deduplication_key)

    if entry_id not in (None, ""):
        set_at_creation = {
            "entry_type": entry_type, "title": title, "tags": tags, "target": target, "decision_status": decision_status,
            "created_by": created_by, "cited_entry_ids": cited, "supersedes_entry_id": superseded_entry_id,
            "deduplication_key": key,
        }
        supplied = sorted(name for name, value in set_at_creation.items() if value not in (None, "", [], {}))
        if supplied:
            raise JournalError(
                "invalid_params",
                f"{', '.join(supplied)} are recorded when an entry is created. "
                "Record a change as a new entry with supersedes_entry_id.",
            )
        return _append_to_existing_entry(
            entry_id=_required_text(entry_id, "entry_id"),
            scope=scope,
            evidence_links=normalized_links,
            amendment_content=content,
            amendment_type=amendment_type,
            rationale=rationale,
        )

    selected_scope = _validate_scope(scope)
    normalized_type = _validate_entry_type(entry_type)
    _assert_entry_type_allowed(selected_scope, normalized_type)
    _assert_links_allowed(selected_scope, normalized_links)
    requested_status = normalized_status = _normalize_decision_status(decision_status)
    warnings: list[str] = []
    entry_id = _new_id("entry")
    now = _now()
    with context_authority_lock():
        access = JournalReadAccess()
        path = journal_db_path(selected_scope)
    request_sha256 = hashlib.sha256(
        _json_dumps(
            {
                "entry_type": normalized_type,
                "title": _optional_text(title),
                "content": _required_text(content, "content"),
                "decision_status": requested_status,
                "target": _normalize_target(target),
                "tags": _normalize_tags(tags),
                "created_by": _optional_text(created_by) or "host_agent",
                # The input and result digests already bind scope and content. Keep old request keys stable.
                "evidence_links": [
                    {k: v for k, v in link.items() if k not in ("clinvar_digest", "read_targets_digest")} for link in normalized_links
                ],
                "cited_entry_ids": sorted(cited),
                "supersedes_entry_id": superseded_entry_id,
            }
        ).encode("utf-8")
    ).hexdigest()
    with _connect(path) as connection:
        access.require_current()
        _init_schema(connection)
        # One writer at a time decides whether this key or this notebook already exists.
        connection.execute("begin immediate")
        agi_record = access.agi_record
        notebook = _ensure_notebook(connection, selected_scope, agi_id=agi_record["agi_id"] if agi_record else None)
        current = _current_agi_snapshots(connection, selected_scope, agi_record=agi_record)
        recorded = entry_recorded_under_key(connection, notebook["notebook_id"], key, request_sha256) if key else None
        if recorded is not None:
            entry = _hydrate_entry(connection, recorded, agi_record=agi_record, current_agi_snapshots=current)
            access.require_current()
            return {
                "status": "completed",
                "journal_scope": selected_scope,
                "notebook": _public_notebook(notebook),
                "entry": entry,
                **(
                    {
                        "changes_from_superseded": changes_from_superseded(
                            connection, recorded, entry["supersedes_entry_id"], current_agi_snapshots=current
                        )
                    }
                    if "supersedes_entry_id" in entry
                    else {}
                ),
                "warnings": [],
                "already_recorded": True,
            }
        rests = any(identifies_genomi_result(link) for link in normalized_links) or rest_on_genomi_evidence(
            connection, cited, current=current
        )
        if normalized_status == "supported" and not (rests and normalized_type in CLAIM_LIKE_ENTRY_TYPES):
            raise JournalError(
                "supported_claim_without_genomi_evidence_or_citation",
                "Only a finding is recorded as supported: an observation or a claim that links a call Genomi "
                "completed in this chat, or cites findings that do.",
            )
        if normalized_type in CLAIM_LIKE_ENTRY_TYPES and normalized_status is None and not rests:
            normalized_status = "unresolved"
            warnings.append("claim_like_entry_without_identified_genomi_evidence:decision_status_set_unresolved")
        if normalized_type == "clinician_question":
            check_clinician_question(_required_text(content, "content"), cited_entry_terms(connection, cited))
        if selected_scope == "genome":
            check_entry_wording(
                "observation" if normalized_type == "clinician_question" else normalized_type,
                [
                    _optional_text(title),
                    *([] if normalized_type == "clinician_question" else [_required_text(content, "content")]),
                    *_host_written_fields(tags, target, [created_by, key], normalized_links),
                ],
                rests_on_genomi_evidence=rests,
            )
        connection.execute(
            """
            insert into journal_entries(
              entry_id, notebook_id, entry_type, title, content, decision_status,
              target_json, tags_json, created_by, created_at, updated_at, superseded_by
            )
            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, null)
            """,
            (
                entry_id,
                notebook["notebook_id"],
                normalized_type,
                _optional_text(title),
                _required_text(content, "content"),
                normalized_status,
                _json_dumps(_normalize_target(target)),
                _json_dumps(_normalize_tags(tags)),
                _optional_text(created_by) or "host_agent",
                now,
                now,
            ),
        )
        for link in normalized_links:
            _insert_link(connection, entry_id, link, now)
        record_citations(connection, entry_id, notebook["notebook_id"], cited)
        if selected_scope == "genome":
            # Record the snapshot behind the result even if selection changes after insertion.
            snapshot = next((link["read_agi_snapshot_id"] for link in normalized_links
                             if link.get("read_agi_snapshot_id")), None)
            record_genome_snapshot(connection, entry_id, snapshot or str((agi_record or _approved_genome())["agi_snapshot_id"]))
        changes: JsonObject | None = None
        if superseded_entry_id:
            record_supersession(connection, entry_id, notebook["notebook_id"], normalized_type, superseded_entry_id)
            changes = changes_from_superseded(
                connection, entry_id, superseded_entry_id, current_agi_snapshots=current
            )
        if normalized_status == "supported" and any(
            link["operation"] == "variant.resolve" and link.get("read_agi_snapshot_id") for link in normalized_links
        ):
            # Under a limited approval only the new entry may be checked here.
            # _insert_link verified each receipt against the current read targets.
            review = current.clinvar_review or clinvar_reviewer(
                connection, _approved_genome(), selected_scope, notebook["scope_id"],
            )
            if review(entry_id):
                raise JournalError(
                    "supported_claim_without_genomi_evidence_or_citation",
                    "Repeat the lookup against the current ClinVar library before relying on it.",
                )
        if key:
            record_entry_key(connection, notebook["notebook_id"], key, request_sha256, entry_id)
        entry = _hydrate_entry(
            connection, entry_id, agi_record=agi_record, current_agi_snapshots=current,
        )
        access.require_current()

    return {
        "status": "completed",
        "journal_scope": selected_scope,
        "notebook": _public_notebook(notebook),
        "entry": entry,
        **({"changes_from_superseded": changes} if changes is not None else {}),
        "warnings": warnings,
    }


def _host_written_fields(tags: object, target: object, created_by: object, links: list[JsonObject]) -> list[str]:
    """Every other field the host writes in words and the journal shows back."""
    return written_text([tags, target, created_by, [link.get(field) for link in links for field in LINK_WORDED_FIELDS]])


def _append_to_existing_entry(
    *,
    entry_id: str,
    scope: str | None,
    evidence_links: list[JsonObject],
    amendment_content: str | None,
    amendment_type: str | None,
    rationale: str | None = None,
) -> JsonObject:
    normalized_type = _validate_amendment_type(amendment_type)
    has_amendment = _optional_text(amendment_content) is not None
    if not has_amendment and not evidence_links:
        raise JournalError("invalid_params", "Provide content and/or evidence_links when entry_id is supplied.")
    access = JournalReadAccess()
    located = _locate_entry(_required_text(entry_id, "entry_id"), scope=scope)
    if located is None:
        raise JournalError("not_found", f"Journal entry not found: {entry_id}")
    selected_scope, path = located
    _assert_links_allowed(selected_scope, evidence_links)
    now = _now()
    amendment: JsonObject | None = None
    with _connect(path) as connection:
        access.require_current()
        _init_schema(connection)
        connection.execute("begin immediate")
        if selected_scope == "genome":
            amended = connection.execute(
                "select entry_type from journal_entries where entry_id = ?", (entry_id,)
            ).fetchone()
            # An amendment is a statement about the entry, so it is read as one.
            check_entry_wording(
                "observation" if amended["entry_type"] == "clinician_question" else amended["entry_type"],
                [_optional_text(amendment_content), _optional_text(rationale), *_host_written_fields(None, None, None, evidence_links)],
                rests_on_genomi_evidence=any(identifies_genomi_result(link) for link in evidence_links)
                or rest_on_genomi_evidence(
                    connection, [entry_id],
                    current=_current_agi_snapshots(connection, selected_scope, agi_record=access.agi_record),
                ),
            )
        if has_amendment:
            amendment_id = _new_id("amendment")
            connection.execute(
                """
                insert into journal_amendments(amendment_id, entry_id, amendment_type, content, rationale, created_at)
                values (?, ?, ?, ?, ?, ?)
                """,
                (
                    amendment_id,
                    entry_id,
                    normalized_type,
                    _required_text(amendment_content, "content"),
                    _optional_text(rationale),
                    now,
                ),
            )
            amendment = {
                "amendment_id": amendment_id,
                "entry_id": entry_id,
                "amendment_type": normalized_type,
                "content": _required_text(amendment_content, "content"),
                "rationale": _optional_text(rationale),
                "created_at": now,
            }
        for link in evidence_links:
            _insert_link(connection, entry_id, link, now)
        connection.execute("update journal_entries set updated_at = ? where entry_id = ?", (now, entry_id))
        entry = _hydrate_entry(connection, entry_id, agi_record=access.agi_record)
        access.require_current()
        notebook = _notebook_for_entry(connection, entry_id)
    result: JsonObject = {
        "status": "completed",
        "journal_scope": selected_scope,
        "notebook": _public_notebook(notebook),
        "entry": entry,
    }
    if amendment is not None:
        result["amendment"] = amendment
    return result
