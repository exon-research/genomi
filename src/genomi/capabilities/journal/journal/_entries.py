"""Reading journal entries back, with their links, amendments and standing."""

from __future__ import annotations

import json
import sqlite3

from ....retrieval import hybrid as retrieval_hybrid
from ....runtime import context as runtime_context
from ._constants import (
    JournalError,
    JsonObject,
)
from ._links import _include_private_evidence, _link_response
from ._snapshots import JournalSnapshots
from ._standing import entry_standing
from ._store import (
    _connect,
    _current_agi_snapshots,
    _init_schema,
    _notebook_entry_rows,
    _selected_scopes,
    journal_db_path,
)
from ._values import _json_loads, _row_dict


def _all_matching_entries(scope: str | None, *, include_private_evidence: bool | None = None) -> list[JsonObject]:
    include_private = _include_private_evidence() if include_private_evidence is None else include_private_evidence
    entries: list[JsonObject] = []
    for selected_scope in _selected_scopes(scope):
        path = journal_db_path(selected_scope)
        if not path.exists():
            continue
        with _connect(path) as connection:
            _init_schema(connection)
            current = _current_agi_snapshots(connection, selected_scope)
            for row in _notebook_entry_rows(connection, selected_scope):
                entries.append(
                    _hydrate_entry(
                        connection,
                        row["entry_id"],
                        include_private_evidence=include_private,
                        current_agi_snapshots=current,
                    )
                )
    entries.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return entries


def _hydrate_entry(
    connection: sqlite3.Connection,
    entry_id: str,
    *,
    include_private_evidence: bool,
    current_agi_snapshots: JournalSnapshots | None = None,
) -> JsonObject:
    row = connection.execute(
        """
        select journal_entries.*, notebooks.scope, notebooks.scope_id, notebooks.privacy_scope as notebook_privacy_scope
        from journal_entries
        join notebooks on notebooks.notebook_id = journal_entries.notebook_id
        where journal_entries.entry_id = ?
        """,
        (entry_id,),
    ).fetchone()
    if row is None:
        raise JournalError("not_found", f"Journal entry not found: {entry_id}")
    entry = _row_dict(row)
    approved_genome = runtime_context.active_accessible_agi_record() if include_private_evidence else None
    links = [
        _link_response(
            _row_dict(link_row),
            include_private_evidence=include_private_evidence
            and (
                entry["scope"] == "genome"
                or (approved_genome is not None and link_row["agi_id"] == approved_genome.get("agi_id"))
            ),
        )
        for link_row in connection.execute(
            """
            select journal_evidence_links.*, journal_link_genomes.agi_id
            from journal_evidence_links
            left join journal_link_genomes on journal_link_genomes.link_id = journal_evidence_links.link_id
            where journal_evidence_links.entry_id = ?
            order by journal_evidence_links.created_at asc
            """,
            (entry_id,),
        )
    ]
    amendments = [
        _row_dict(amendment_row)
        for amendment_row in connection.execute(
            "select * from journal_amendments where entry_id = ? order by created_at asc",
            (entry_id,),
        )
    ]
    return {
        "entry_id": entry["entry_id"],
        "notebook_id": entry["notebook_id"],
        "scope": entry["scope"],
        "scope_id": entry["scope_id"],
        "entry_type": entry["entry_type"],
        "title": entry.get("title"),
        "content": entry["content"],
        "decision_status": entry.get("decision_status"),
        "target": _json_loads(entry["target_json"], {}),
        "tags": _json_loads(entry["tags_json"], []),
        "created_by": entry["created_by"],
        "created_at": entry["created_at"],
        "updated_at": entry["updated_at"],
        "superseded_by": entry.get("superseded_by"),
        "evidence_links": links,
        "amendments": amendments,
        **entry_standing(
            connection,
            entry_id,
            current_agi_snapshots=(
                _current_agi_snapshots(connection, entry["scope"])
                if current_agi_snapshots is None
                else current_agi_snapshots
            ),
        ),
    }


def _entry_matches(
    entry: JsonObject,
    *,
    entry_type: str | None,
    tags: list[str],
    target: JsonObject | None,
    tokens: list[str],
    created_by: str | None = None,
    evidence_operation: str | None = None,
) -> bool:
    if entry_type and entry.get("entry_type") != entry_type:
        return False
    if evidence_operation and evidence_operation not in {
        link["operation"] for link in entry.get("evidence_links") or []
    }:
        return False
    if created_by and entry.get("created_by") != created_by:
        return False
    entry_tags = {str(tag).lower() for tag in entry.get("tags") or []}
    if tags and not {tag.lower() for tag in tags}.issubset(entry_tags):
        return False
    if target is not None and not _target_matches(entry.get("target") or {}, target):
        return False
    if tokens:
        haystack = " ".join(
            [
                str(entry.get("title") or ""),
                str(entry.get("content") or ""),
                json.dumps(entry.get("target") or {}, sort_keys=True),
                json.dumps(entry.get("tags") or [], sort_keys=True),
                json.dumps(entry.get("evidence_links") or [], sort_keys=True),
            ]
        ).lower()
        if not all(token in haystack for token in tokens):
            return False
    return True


def _journal_retrieval_document(entry: JsonObject) -> retrieval_hybrid.RetrievalDocument:
    return retrieval_hybrid.RetrievalDocument(
        doc_id=str(entry.get("entry_id") or ""),
        fields={
            "title": str(entry.get("title") or ""),
            "content": str(entry.get("content") or ""),
            "target": json.dumps(entry.get("target") or {}, sort_keys=True),
            "tags": " ".join(str(tag) for tag in entry.get("tags") or []),
            "evidence": json.dumps(entry.get("evidence_links") or [], sort_keys=True),
        },
        payload=entry,
        facets={"entry_type": [str(entry.get("entry_type") or "")], "scope": [str(entry.get("scope") or "")]},
    )


def _target_matches(entry_target: JsonObject, requested: JsonObject) -> bool:
    for key, value in requested.items():
        if key not in entry_target:
            return False
        if str(entry_target.get(key)).lower() != str(value).lower():
            return False
    return True


def _compact_entry(entry: JsonObject) -> JsonObject:
    return {
        "entry_id": entry.get("entry_id"),
        "entry_type": entry.get("entry_type"),
        "title": entry.get("title"),
        "content": entry.get("content"),
        "decision_status": entry.get("decision_status"),
        "target": entry.get("target") or {},
        "tags": entry.get("tags") or [],
        "evidence_link_count": len(entry.get("evidence_links") or []),
        "created_by": entry.get("created_by"),
        "created_at": entry.get("created_at"),
        **{
            key: entry[key]
            for key in (
                "version",
                "supersedes_entry_id",
                "genome_snapshot",
                "cited_entries",
                "cited_evidence_operations",
                "review_reasons",
            )
            if key in entry
        },
    }


def _memory_type(entry: JsonObject, links: list[JsonObject]) -> str:
    if entry.get("entry_type") == "decision":
        return "decision_memory"
    if links:
        return "tool_trajectory_memory"
    return "notebook_memory"
