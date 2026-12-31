"""Reading journal entries back, with their links, amendments and standing."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable

from ....retrieval import hybrid as retrieval_hybrid
from ._constants import (
    JournalError,
    JsonObject,
)
from ._links import JournalReadAccess, _link_response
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


def _all_matching_entries(
    scope: str | None, *, access: JournalReadAccess, include_private_evidence: bool = True,
) -> list[JsonObject]:
    entries: list[JsonObject] = []
    for selected_scope in _selected_scopes(scope):
        path = journal_db_path(selected_scope)
        if not path.exists():
            continue
        with _connect(path) as connection:
            access.require_current()
            agi_record = access.agi_record
            _init_schema(connection)
            current = _current_agi_snapshots(connection, selected_scope, agi_record=agi_record)
            rows = _notebook_entry_rows(connection, selected_scope)
            batch = _searchable_entries(connection, rows, agi_record=agi_record if include_private_evidence else None)
            entries.extend(_with_history(entry, connection, current) for entry in batch)
    entries.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return entries


def _hydrate_entry(
    connection: sqlite3.Connection,
    entry_id: str,
    *,
    agi_record: JsonObject | None,
    current_agi_snapshots: JournalSnapshots | None = None,
) -> JsonObject:
    row = connection.execute(
        """
        select journal_entries.*, notebooks.scope, notebooks.scope_id
        from journal_entries
        join notebooks on notebooks.notebook_id = journal_entries.notebook_id
        where journal_entries.entry_id = ?
        """,
        (entry_id,),
    ).fetchone()
    if row is None:
        raise JournalError("not_found", f"Journal entry not found: {entry_id}")
    entry, = _searchable_entries(connection, [row], agi_record=agi_record)
    current = current_agi_snapshots or _current_agi_snapshots(connection, entry["scope"], agi_record=agi_record)
    return _with_history(entry, connection, current)


def _searchable_entries(
    connection: sqlite3.Connection, rows: Iterable[sqlite3.Row], *, agi_record: JsonObject | None,
    tags: list[str] | None = None, target: JsonObject | None = None,
) -> list[JsonObject]:
    """Rank only on visible entry fields and links, before reading the page's review history."""
    entries = {}
    for row in rows:
        entry = _entry_fields(row)
        if _entry_matches(entry, tags=tags, target=target):
            entries[entry["entry_id"]] = entry

    ids = list(entries)
    batch_size = connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
    for start in range(0, len(ids), batch_size):
        batch = ids[start:start + batch_size]
        links = connection.execute(
            f"""
            select l.*, g.agi_id from journal_evidence_links l
            left join journal_link_genomes g using (link_id)
            where l.entry_id in ({",".join("?" for _ in batch)})
            order by l.entry_id, l.created_at, l.rowid
            """,
            batch,
        )
        for link in links:
            entry = entries[link["entry_id"]]
            agi_id = entry["scope_id"] if entry["scope"] == "genome" else link["agi_id"]
            entry["evidence_links"].append(_link_response(
                _row_dict(link), include_private_evidence=agi_record is not None and agi_record["agi_id"] == agi_id,
            ))
    return list(entries.values())


def _entry_fields(entry: sqlite3.Row) -> JsonObject:
    return {
        "entry_id": entry["entry_id"],
        "notebook_id": entry["notebook_id"],
        "scope": entry["scope"],
        "scope_id": entry["scope_id"],
        "entry_type": entry["entry_type"],
        "title": entry["title"],
        "content": entry["content"],
        "decision_status": entry["decision_status"],
        "target": _json_loads(entry["target_json"], {}),
        "tags": _json_loads(entry["tags_json"], []),
        "created_by": entry["created_by"],
        "created_at": entry["created_at"],
        "updated_at": entry["updated_at"],
        "superseded_by": entry["superseded_by"],
        "evidence_links": [],
    }


def _with_history(entry: JsonObject, connection: sqlite3.Connection, current: JournalSnapshots) -> JsonObject:
    entry_id = entry["entry_id"]
    amendments = [
        _row_dict(amendment_row)
        for amendment_row in connection.execute(
            "select * from journal_amendments where entry_id = ? order by created_at asc",
            (entry_id,),
        )
    ]
    return {
        **entry,
        "amendments": amendments,
        **entry_standing(connection, entry_id, current_agi_snapshots=current),
    }


def _entry_matches(entry: JsonObject, *, tags: list[str] | None, target: JsonObject | None) -> bool:
    if tags:
        entry_tags = {str(tag).lower() for tag in entry.get("tags") or []}
        if not {tag.lower() for tag in tags}.issubset(entry_tags):
            return False
    return target is None or _target_matches(entry.get("target") or {}, target)


def _matches_tokens(entry: JsonObject, tokens: list[str]) -> bool:
    haystack = " ".join(
        [
            str(entry.get("title") or ""),
            str(entry.get("content") or ""),
            json.dumps(entry.get("target") or {}, sort_keys=True),
            json.dumps(entry.get("tags") or [], sort_keys=True),
            json.dumps(entry.get("evidence_links") or [], sort_keys=True),
        ]
    ).lower()
    return all(token in haystack for token in tokens)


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
