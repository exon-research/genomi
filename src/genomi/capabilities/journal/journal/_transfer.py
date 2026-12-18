"""Carry a genome's journal with a copy of that genome.

Records travel as validated JSON, never as a database file. A restore adds
what the receiving journal lacks and changes nothing it already holds.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Callable

from ....runtime.private_storage import PRIVATE_FILE_MODE
from ._constants import AMENDMENT_TYPES, DECISION_STATUSES, ENTRY_TYPES, JournalError, JsonObject
from ._helpers import (
    JOURNAL_DB_NAME,
    _approved_genome,
    _connect,
    _ensure_notebook,
    _init_schema,
    _json_dumps,
    _json_loads,
    journal_db_path,
)
from ._standing import record_genome_snapshot, record_snapshot_copy

_RECORD_ID = re.compile(r"(entry|link|amendment)_[0-9a-f]{32}")
_SNAPSHOT_ID = re.compile(r"agi-snapshot-sha256-[a-f0-9]{64}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_LINK_TEXT_FIELDS = ("evidence_id", "finding_id", "coverage_state", "input_digest", "output_digest", "source_url")


def write_genome_records(destination: Path, *, agi_snapshot_id: str) -> JsonObject:
    """Write the approved genome's journal records for sealing. Nothing is written for an empty journal."""
    genome = _approved_genome()
    if genome.get("agi_snapshot_id") != agi_snapshot_id:
        raise JournalError("approved_active_snapshot_required", "The journal of the approved genome snapshot is required.")
    entries, copies = _genome_records(journal_db_path("genome"), str(genome["agi_id"]))
    if entries:
        records = {"agi_snapshot_id": agi_snapshot_id, "entries": entries, "copied_snapshots": copies}
        payload = json.dumps(records, sort_keys=True).encode("utf-8")
        descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, PRIVATE_FILE_MODE)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    return {"journal_entry_count": len(entries)}


def read_genome_records(path: Path | None, *, copied_from_agi_snapshot_id: str) -> Callable[[], JsonObject]:
    """Check carried records now. The returned call merges them into the approved genome's journal.

    The records must belong to the snapshot the incoming index was copied from.
    """
    if path is None:
        return lambda: {"journal_entry_count": 0, "journal_entries_added": 0}
    try:
        records = json.loads(path.read_bytes())
    except (ValueError, OSError) as exc:
        raise JournalError("invalid_transfer_journal", "The carried journal is not readable.") from exc
    _validate(records)
    if records["agi_snapshot_id"] != copied_from_agi_snapshot_id:
        raise JournalError("transfer_journal_mismatch", "The carried journal belongs to another genome snapshot.")
    return lambda: _merge(records)


def carry_replaced_genome_records(replaced_project_dir: Path, replaced_agi_id: str) -> JsonObject:
    """Bring the journal of the index this one replaced into the approved genome's journal.

    Entries keep the snapshot they were written against, so those about records
    the incoming index no longer holds are listed for review.
    """
    entries, copies = _genome_records(Path(replaced_project_dir) / JOURNAL_DB_NAME, replaced_agi_id)
    if not entries:
        return {"journal_entries_kept_from_replaced_index": 0}
    merged = _merge({"entries": entries, "copied_snapshots": copies})
    return {"journal_entries_kept_from_replaced_index": merged["journal_entries_added"]}


def keep_entries_current_after_migration(
    project_dir: Path, agi_snapshot_id: str, previous_agi_snapshot_id: str
) -> None:
    """A migrated index holds the same genome records under a new snapshot id."""
    path = Path(project_dir) / JOURNAL_DB_NAME
    if path.exists():
        with _connect(path) as connection:
            _init_schema(connection)
            record_snapshot_copy(connection, agi_snapshot_id, previous_agi_snapshot_id)


def _genome_records(path: Path, agi_id: str) -> tuple[list[JsonObject], list[JsonObject]]:
    if not path.exists():
        return [], []
    with _connect(path) as connection:
        _init_schema(connection)
        entries = [_entry_record(connection, row) for row in connection.execute(
            """
            select journal_entries.* from journal_entries
            join notebooks on notebooks.notebook_id = journal_entries.notebook_id
            where notebooks.scope = 'genome' and notebooks.scope_id = ?
            order by journal_entries.rowid
            """,
            (agi_id,),
        ).fetchall()]
        copies = [dict(row) for row in connection.execute(
            "select agi_snapshot_id, copied_from_agi_snapshot_id from journal_genome_snapshot_copies order by agi_snapshot_id"
        )]
    return entries, copies


def _entry_record(connection, row) -> JsonObject:
    entry_id = row["entry_id"]
    snapshot = connection.execute(
        "select agi_snapshot_id from journal_entry_genome_snapshots where entry_id = ?", (entry_id,)
    ).fetchone()
    key = connection.execute(
        "select deduplication_key, request_sha256 from journal_entry_keys where entry_id = ?", (entry_id,)
    ).fetchone()
    return {
        "entry_id": entry_id,
        "entry_type": row["entry_type"],
        "title": row["title"],
        "content": row["content"],
        "decision_status": row["decision_status"],
        "target": _json_loads(row["target_json"], {}),
        "tags": _json_loads(row["tags_json"], []),
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "agi_snapshot_id": snapshot["agi_snapshot_id"] if snapshot else None,
        "superseded_by": row["superseded_by"],
        "deduplication_key": dict(key) if key else None,
        "evidence_links": [
            {
                "link_id": link["link_id"],
                "operation": link["operation"],
                **{field: link[field] for field in _LINK_TEXT_FIELDS},
                "linked_payload": _json_loads(link["linked_payload_json"], {}),
                "created_at": link["created_at"],
            }
            for link in connection.execute(
                "select * from journal_evidence_links where entry_id = ? order by rowid", (entry_id,)
            ).fetchall()
        ],
        "amendments": [
            {key: amendment[key] for key in ("amendment_id", "amendment_type", "content", "rationale", "created_at")}
            for amendment in connection.execute(
                "select * from journal_amendments where entry_id = ? order by rowid", (entry_id,)
            ).fetchall()
        ],
        "cited_entry_ids": [
            cited["cited_entry_id"]
            for cited in connection.execute(
                "select cited_entry_id from journal_entry_citations where entry_id = ? order by cited_entry_id", (entry_id,)
            ).fetchall()
        ],
    }


def _validate(records: object) -> None:
    def check(condition: object) -> None:
        if not condition:
            raise JournalError("invalid_transfer_journal", "The carried journal does not match the journal record contract.")

    def text(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip())

    def optional_text(value: object) -> bool:
        return value is None or isinstance(value, str)

    def record_id(value: object, kind: str) -> bool:
        return isinstance(value, str) and bool(_RECORD_ID.fullmatch(value)) and value.startswith(kind + "_")

    def snapshot_id(value: object) -> bool:
        return isinstance(value, str) and bool(_SNAPSHOT_ID.fullmatch(value))

    def timestamp(value: object) -> bool:
        try:
            return isinstance(value, str) and datetime.fromisoformat(value.replace("Z", "+00:00")) is not None
        except ValueError:
            return False

    def acyclic(follows: dict[str, list[str]]) -> bool:
        """No record leads back to itself through the records it points at."""
        settled: set[str] = set()
        for start in follows:
            if start in settled:
                continue
            pending = [(start, iter(follows[start]))]
            on_path = {start}
            while pending:
                node, rest = pending[-1]
                step = next(rest, None)
                if step is None:
                    pending.pop()
                    on_path.discard(node)
                    settled.add(node)
                elif step in on_path:
                    return False
                elif step not in settled:
                    on_path.add(step)
                    pending.append((step, iter(follows[step])))
        return True

    check(isinstance(records, dict) and set(records) == {"agi_snapshot_id", "entries", "copied_snapshots"})
    check(snapshot_id(records["agi_snapshot_id"]))
    entries, copies = records["entries"], records["copied_snapshots"]
    check(isinstance(entries, list) and entries and isinstance(copies, list))
    check(all(isinstance(entry, dict) and record_id(entry.get("entry_id"), "entry") for entry in entries))
    entry_ids = [entry["entry_id"] for entry in entries]
    check(len(entry_ids) == len(set(entry_ids)))
    for entry in entries:
        check(set(entry) == {
            "entry_id", "entry_type", "title", "content", "decision_status", "target", "tags", "created_by",
            "created_at", "updated_at", "agi_snapshot_id", "superseded_by", "deduplication_key",
            "evidence_links", "amendments", "cited_entry_ids",
        })
        check(entry["superseded_by"] is None or entry["superseded_by"] in entry_ids)
        key = entry["deduplication_key"]
        check(key is None or (
            isinstance(key, dict) and set(key) == {"deduplication_key", "request_sha256"}
            and text(key["deduplication_key"]) and isinstance(key["request_sha256"], str)
            and bool(_SHA256.fullmatch(key["request_sha256"]))
        ))
        check(entry["entry_type"] in ENTRY_TYPES and text(entry["content"]) and optional_text(entry["title"]))
        check(entry["decision_status"] is None or entry["decision_status"] in DECISION_STATUSES)
        check(isinstance(entry["target"], dict) and isinstance(entry["tags"], list) and all(text(tag) for tag in entry["tags"]))
        check(text(entry["created_by"]) and timestamp(entry["created_at"]) and timestamp(entry["updated_at"]))
        check(snapshot_id(entry["agi_snapshot_id"]))
        check(isinstance(entry["evidence_links"], list) and isinstance(entry["amendments"], list))
        for link in entry["evidence_links"]:
            check(isinstance(link, dict) and set(link) == {"link_id", "operation", *_LINK_TEXT_FIELDS, "linked_payload", "created_at"})
            check(record_id(link["link_id"], "link") and text(link["operation"]) and timestamp(link["created_at"]))
            check(all(optional_text(link[field]) for field in _LINK_TEXT_FIELDS) and isinstance(link["linked_payload"], dict))
        for amendment in entry["amendments"]:
            check(isinstance(amendment, dict)
                  and set(amendment) == {"amendment_id", "amendment_type", "content", "rationale", "created_at"})
            check(record_id(amendment["amendment_id"], "amendment") and amendment["amendment_type"] in AMENDMENT_TYPES)
            check(text(amendment["content"]) and optional_text(amendment["rationale"]) and timestamp(amendment["created_at"]))
        cited = entry["cited_entry_ids"]
        check(isinstance(cited, list) and all(isinstance(item, str) for item in cited))
        check(len(cited) == len(set(cited)) and set(cited) <= set(entry_ids))
    # An entry is replaced once, by a different entry of its own kind, and no chain of versions or citations loops.
    kinds = {entry["entry_id"]: entry["entry_type"] for entry in entries}
    successors = [entry["superseded_by"] for entry in entries if entry["superseded_by"]]
    check(len(successors) == len(set(successors)))
    check(all(kinds[entry["superseded_by"]] == entry["entry_type"] for entry in entries if entry["superseded_by"]))
    check(acyclic({entry["entry_id"]: [entry["superseded_by"]] if entry["superseded_by"] else [] for entry in entries}))
    check(acyclic({entry["entry_id"]: entry["cited_entry_ids"] for entry in entries}))
    for copy in copies:
        check(isinstance(copy, dict) and set(copy) == {"agi_snapshot_id", "copied_from_agi_snapshot_id"})
        check(snapshot_id(copy["agi_snapshot_id"]) and snapshot_id(copy["copied_from_agi_snapshot_id"]))
        check(copy["agi_snapshot_id"] != copy["copied_from_agi_snapshot_id"])
    check(len({copy["agi_snapshot_id"] for copy in copies}) == len(copies))
    check(acyclic({
        **{copy["copied_from_agi_snapshot_id"]: [] for copy in copies},
        **{copy["agi_snapshot_id"]: [copy["copied_from_agi_snapshot_id"]] for copy in copies},
    }))


def _merge(records: JsonObject) -> JsonObject:
    """Add the records the approved genome's journal lacks. What it already holds stays as it is."""
    genome = _approved_genome()
    added = 0
    with _connect(journal_db_path("genome")) as connection:
        _init_schema(connection)
        connection.execute("begin immediate")
        notebook_id = _ensure_notebook(connection, "genome")["notebook_id"]

        def lacks(table: str, **key: str) -> bool:
            where = " and ".join(f"{column} = ?" for column in key)
            return connection.execute(f"select 1 from {table} where {where}", tuple(key.values())).fetchone() is None

        # This index is a copy of the snapshot it came from. That fact is the receiver's own.
        if genome.get("agi_origin_snapshot_id"):
            record_snapshot_copy(connection, str(genome["agi_snapshot_id"]), str(genome["agi_origin_snapshot_id"]))
        for copy in records["copied_snapshots"]:
            record_snapshot_copy(connection, copy["agi_snapshot_id"], copy["copied_from_agi_snapshot_id"])
        for entry in records["entries"]:
            entry_id = entry["entry_id"]
            if lacks("journal_entries", entry_id=entry_id):
                connection.execute(
                    """
                    insert into journal_entries(
                      entry_id, notebook_id, entry_type, title, content, decision_status,
                      target_json, tags_json, created_by, created_at, updated_at, superseded_by
                    )
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, null)
                    """,
                    (
                        entry_id, notebook_id, entry["entry_type"], entry["title"], entry["content"],
                        entry["decision_status"], _json_dumps(entry["target"]), _json_dumps(entry["tags"]),
                        entry["created_by"], entry["created_at"], entry["updated_at"],
                    ),
                )
                record_genome_snapshot(connection, entry_id, entry["agi_snapshot_id"])
                added += 1
            for link in entry["evidence_links"]:
                if lacks("journal_evidence_links", link_id=link["link_id"]):
                    connection.execute(
                        """
                        insert into journal_evidence_links(
                          link_id, entry_id, operation, evidence_id, finding_id, coverage_state,
                          input_digest, output_digest, source_url, linked_payload_json, created_at
                        )
                        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            link["link_id"], entry_id, link["operation"], *(link[field] for field in _LINK_TEXT_FIELDS),
                            _json_dumps(link["linked_payload"]), link["created_at"],
                        ),
                    )
            for amendment in entry["amendments"]:
                if lacks("journal_amendments", amendment_id=amendment["amendment_id"]):
                    connection.execute(
                        """
                        insert into journal_amendments(amendment_id, entry_id, amendment_type, content, rationale, created_at)
                        values (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            amendment["amendment_id"], entry_id, amendment["amendment_type"], amendment["content"],
                            amendment["rationale"], amendment["created_at"],
                        ),
                    )
        for entry in records["entries"]:
            entry_id = entry["entry_id"]
            for cited_entry_id in entry["cited_entry_ids"]:
                if lacks("journal_entry_citations", entry_id=entry_id, cited_entry_id=cited_entry_id):
                    connection.execute(
                        "insert into journal_entry_citations(entry_id, cited_entry_id) values (?, ?)",
                        (entry_id, cited_entry_id),
                    )
            # An entry both journals revised keeps the version this journal already chose.
            if entry["superseded_by"] and lacks("journal_entries", superseded_by=entry["superseded_by"]):
                connection.execute(
                    "update journal_entries set superseded_by = ? where entry_id = ? and superseded_by is null",
                    (entry["superseded_by"], entry_id),
                )
            key = entry["deduplication_key"]
            if key and lacks("journal_entry_keys", notebook_id=notebook_id, deduplication_key=key["deduplication_key"]):
                connection.execute(
                    """
                    insert into journal_entry_keys(notebook_id, deduplication_key, entry_id, request_sha256)
                    values (?, ?, ?, ?)
                    """,
                    (notebook_id, key["deduplication_key"], entry_id, key["request_sha256"]),
                )
    return {"journal_entry_count": len(records["entries"]), "journal_entries_added": added}
