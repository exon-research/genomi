"""What a journal record rests on, and whether that still holds.

Records are append-only in the database itself. A genome's entry is bound to
the exact genome snapshot it was written against, and an entry may cite the
entries it rests on. Standing is derived when an entry is read, so a later
correction or a rebuilt genome index shows on every entry that depended on it.
"""

from __future__ import annotations

import sqlite3

from ._constants import JournalError, JsonObject
from ._origin import is_genomi_operation

APPEND_ONLY_TABLES = (
    "journal_evidence_links",
    "journal_amendments",
    "journal_entry_citations",
    "journal_entry_genome_snapshots",
    "journal_genome_snapshot_copies",
    "journal_entry_keys",
)

# The entry row keeps its content for life. Only its activity time moves.
ENTRY_CONTENT_COLUMNS = (
    "entry_id",
    "notebook_id",
    "entry_type",
    "title",
    "content",
    "decision_status",
    "target_json",
    "tags_json",
    "created_by",
    "created_at",
)

STANDING_SCHEMA = """
create table if not exists journal_entry_citations (
  entry_id text not null references journal_entries(entry_id),
  cited_entry_id text not null references journal_entries(entry_id),
  primary key (entry_id, cited_entry_id)
) without rowid;

create index if not exists journal_entry_citations_cited_idx on journal_entry_citations(cited_entry_id);

create table if not exists journal_entry_genome_snapshots (
  entry_id text primary key references journal_entries(entry_id),
  agi_snapshot_id text not null
) without rowid;

create table if not exists journal_genome_snapshot_copies (
  agi_snapshot_id text primary key,
  copied_from_agi_snapshot_id text not null
) without rowid;

create table if not exists journal_entry_keys (
  notebook_id text not null references notebooks(notebook_id),
  deduplication_key text not null,
  entry_id text not null references journal_entries(entry_id),
  request_sha256 text not null,
  primary key (notebook_id, deduplication_key)
) without rowid;

create index if not exists journal_entries_superseded_by_idx on journal_entries(superseded_by);

create trigger if not exists journal_entries_supersession_is_final
before update of superseded_by on journal_entries
when old.superseded_by is not null
begin select raise(abort, 'journal_records_are_append_only'); end;

create trigger if not exists journal_entries_keep_content
before update of {entry_columns} on journal_entries
begin select raise(abort, 'journal_records_are_append_only'); end;

create trigger if not exists journal_entries_are_kept
before delete on journal_entries
begin select raise(abort, 'journal_records_are_append_only'); end;
""".format(entry_columns=", ".join(ENTRY_CONTENT_COLUMNS)) + "".join(
    f"""
create trigger if not exists {table}_keep_content
before update on {table}
begin select raise(abort, 'journal_records_are_append_only'); end;

create trigger if not exists {table}_are_kept
before delete on {table}
begin select raise(abort, 'journal_records_are_append_only'); end;
"""
    for table in APPEND_ONLY_TABLES
)

_AMENDMENT_REASONS = {"correction": "corrected", "supersession": "superseded"}
_STATUS_REASONS = {"unresolved": "unresolved", "unsupported": "unsupported", "superseded": "superseded"}


def normalize_cited_entry_ids(value: object) -> list[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise JournalError("invalid_params", "cited_entry_ids must be an array of journal entry ids.")
    cited = [item.strip() for item in value]
    if len(cited) != len(set(cited)):
        raise JournalError("invalid_params", "cited_entry_ids must not repeat an entry.")
    return cited


def record_citations(connection: sqlite3.Connection, entry_id: str, notebook_id: str, cited_entry_ids: list[str]) -> None:
    """An entry may rest only on records of the journal it is written to."""
    for cited_entry_id in cited_entry_ids:
        known = connection.execute(
            "select 1 from journal_entries where entry_id = ? and notebook_id = ?",
            (cited_entry_id, notebook_id),
        ).fetchone()
        if known is None:
            raise JournalError(
                "cited_entry_not_in_journal",
                f"Cited journal entry is not in this journal: {cited_entry_id}",
            )
        connection.execute(
            "insert into journal_entry_citations(entry_id, cited_entry_id) values (?, ?)",
            (entry_id, cited_entry_id),
        )


def record_supersession(
    connection: sqlite3.Connection,
    entry_id: str,
    notebook_id: str,
    entry_type: str,
    superseded_entry_id: str,
) -> None:
    """A new entry replaces the latest version of an entry of the same kind in the same journal."""
    replaced = connection.execute(
        "select entry_type, superseded_by from journal_entries where entry_id = ? and notebook_id = ?",
        (superseded_entry_id, notebook_id),
    ).fetchone()
    if replaced is None:
        raise JournalError(
            "superseded_entry_not_in_journal",
            f"Superseded journal entry is not in this journal: {superseded_entry_id}",
        )
    if replaced["entry_type"] != entry_type:
        raise JournalError(
            "superseded_entry_type_mismatch",
            f"A {entry_type} entry cannot supersede a {replaced['entry_type']} entry.",
        )
    if replaced["superseded_by"] is not None:
        raise JournalError(
            "entry_already_superseded",
            f"Supersede the latest version instead: {latest_version_id(connection, superseded_entry_id)}",
        )
    connection.execute(
        "update journal_entries set superseded_by = ? where entry_id = ?",
        (entry_id, superseded_entry_id),
    )


def latest_version_id(connection: sqlite3.Connection, entry_id: str) -> str:
    while True:
        row = connection.execute("select superseded_by from journal_entries where entry_id = ?", (entry_id,)).fetchone()
        if row is None or row["superseded_by"] is None:
            return entry_id
        entry_id = row["superseded_by"]


def changes_from_superseded(connection: sqlite3.Connection, entry_id: str, superseded_entry_id: str) -> JsonObject:
    """What a new version rests on that the version it replaces did not, and the reverse."""
    def cited(of_entry_id: str) -> set[str]:
        return {
            row["cited_entry_id"]
            for row in connection.execute(
                "select cited_entry_id from journal_entry_citations where entry_id = ?", (of_entry_id,)
            )
        }

    def snapshot(of_entry_id: str) -> str | None:
        row = connection.execute(
            "select agi_snapshot_id from journal_entry_genome_snapshots where entry_id = ?", (of_entry_id,)
        ).fetchone()
        return row["agi_snapshot_id"] if row else None

    cited_before, cited_now = cited(superseded_entry_id), cited(entry_id)
    operations_before = _evidence_operations(connection, superseded_entry_id)
    operations_now = _evidence_operations(connection, entry_id)
    return {
        "cited_entry_ids_added": sorted(cited_now - cited_before),
        "cited_entry_ids_removed": sorted(cited_before - cited_now),
        "evidence_operations_added": sorted(operations_now - operations_before),
        "evidence_operations_removed": sorted(operations_before - operations_now),
        "genome_snapshot_changed": snapshot(entry_id) != snapshot(superseded_entry_id),
    }


def _entry_operations(connection: sqlite3.Connection, entry_id: str, *, genomi: bool) -> set[str]:
    """Operations named by an entry's own links: Genomi's evidence, or what the host supplied."""
    return {
        row["operation"]
        for row in connection.execute(
            "select distinct operation from journal_evidence_links where entry_id = ?", (entry_id,)
        )
        if is_genomi_operation(row["operation"]) is genomi
    }


def _evidence_operations(connection: sqlite3.Connection, entry_id: str) -> set[str]:
    """Genomi operations behind an entry's own evidence links and those of the entries it cites."""
    return {
        row["operation"]
        for row in connection.execute(
            """
            select operation from journal_evidence_links where entry_id = ?
            union
            select journal_evidence_links.operation from journal_entry_citations
            join journal_evidence_links on journal_evidence_links.entry_id = journal_entry_citations.cited_entry_id
            where journal_entry_citations.entry_id = ?
            """,
            (entry_id, entry_id),
        )
        if is_genomi_operation(row["operation"])
    }


def record_entry_key(
    connection: sqlite3.Connection,
    notebook_id: str,
    deduplication_key: str,
    request_sha256: str,
    entry_id: str,
) -> None:
    connection.execute(
        "insert into journal_entry_keys(notebook_id, deduplication_key, entry_id, request_sha256) values (?, ?, ?, ?)",
        (notebook_id, deduplication_key, entry_id, request_sha256),
    )


def entry_recorded_under_key(
    connection: sqlite3.Connection,
    notebook_id: str,
    deduplication_key: str,
    request_sha256: str,
) -> str | None:
    """The entry already written for this key. The same key never names two different requests."""
    row = connection.execute(
        "select entry_id, request_sha256 from journal_entry_keys where notebook_id = ? and deduplication_key = ?",
        (notebook_id, deduplication_key),
    ).fetchone()
    if row is None:
        return None
    if row["request_sha256"] != request_sha256:
        raise JournalError(
            "deduplication_key_conflict",
            "This deduplication_key already records a different entry in this journal.",
        )
    return row["entry_id"]


def record_genome_snapshot(connection: sqlite3.Connection, entry_id: str, agi_snapshot_id: str) -> None:
    connection.execute(
        "insert into journal_entry_genome_snapshots(entry_id, agi_snapshot_id) values (?, ?)",
        (entry_id, agi_snapshot_id),
    )


def record_snapshot_copy(connection: sqlite3.Connection, agi_snapshot_id: str, copied_from_agi_snapshot_id: str) -> None:
    """A copied genome index holds the same records as the snapshot it was copied from."""
    connection.execute(
        "insert or ignore into journal_genome_snapshot_copies(agi_snapshot_id, copied_from_agi_snapshot_id) values (?, ?)",
        (agi_snapshot_id, copied_from_agi_snapshot_id),
    )


def snapshots_with_current_content(connection: sqlite3.Connection, agi_snapshot_id: str | None) -> frozenset[str]:
    """The current genome snapshot and every snapshot it was copied from."""
    current: set[str] = set()
    while agi_snapshot_id and agi_snapshot_id not in current:
        current.add(agi_snapshot_id)
        row = connection.execute(
            "select copied_from_agi_snapshot_id from journal_genome_snapshot_copies where agi_snapshot_id = ?",
            (agi_snapshot_id,),
        ).fetchone()
        agi_snapshot_id = row["copied_from_agi_snapshot_id"] if row else None
    return frozenset(current)


def entry_standing(
    connection: sqlite3.Connection,
    entry_id: str,
    *,
    current_agi_snapshot_ids: frozenset[str],
) -> JsonObject:
    """Fields describing what this entry rests on, present only when they apply."""
    standing: JsonObject = {}
    reasons: list[str] = []

    snapshot = connection.execute(
        "select agi_snapshot_id from journal_entry_genome_snapshots where entry_id = ?",
        (entry_id,),
    ).fetchone()
    if snapshot is not None:
        is_current = snapshot["agi_snapshot_id"] in current_agi_snapshot_ids
        standing["genome_snapshot"] = {"agi_snapshot_id": snapshot["agi_snapshot_id"], "is_current": is_current}
        if not is_current:
            reasons.append("recorded_against_earlier_genome_snapshot")

    reasons.extend(_own_reasons(connection, entry_id))

    replaced = connection.execute("select entry_id from journal_entries where superseded_by = ?", (entry_id,)).fetchone()
    replaced_by = connection.execute("select superseded_by from journal_entries where entry_id = ?", (entry_id,)).fetchone()
    if replaced is not None or (replaced_by is not None and replaced_by["superseded_by"] is not None):
        standing["version"] = _version(connection, entry_id)
    if replaced is not None:
        standing["supersedes_entry_id"] = replaced["entry_id"]

    cited_entries: list[JsonObject] = []
    for row in connection.execute(
        """
        select journal_entries.entry_id, journal_entries.entry_type, journal_entries.decision_status,
               journal_entries.superseded_by
        from journal_entry_citations
        join journal_entries on journal_entries.entry_id = journal_entry_citations.cited_entry_id
        where journal_entry_citations.entry_id = ?
        order by journal_entries.rowid asc
        """,
        (entry_id,),
    ):
        cited_reasons = _own_reasons(connection, row["entry_id"])
        status_reason = _STATUS_REASONS.get(str(row["decision_status"] or ""))
        if status_reason and status_reason not in cited_reasons:
            cited_reasons.append(status_reason)
        cited_snapshot = connection.execute(
            "select agi_snapshot_id from journal_entry_genome_snapshots where entry_id = ?",
            (row["entry_id"],),
        ).fetchone()
        if cited_snapshot is not None and cited_snapshot["agi_snapshot_id"] not in current_agi_snapshot_ids:
            cited_reasons.append("recorded_against_earlier_genome_snapshot")
        cited_entries.append(
            {
                "entry_id": row["entry_id"],
                "entry_type": row["entry_type"],
                "decision_status": row["decision_status"],
                "evidence_operations": sorted(_entry_operations(connection, row["entry_id"], genomi=True)),
                **(
                    {"host_supplied_operations": sorted(supplied)}
                    if (supplied := _entry_operations(connection, row["entry_id"], genomi=False))
                    else {}
                ),
                **({"superseded_by": row["superseded_by"]} if row["superseded_by"] else {}),
                **({"review_reasons": cited_reasons} if cited_reasons else {}),
            }
        )
        reasons.extend(f"cited_entry_{reason}" for reason in cited_reasons)
    if cited_entries:
        standing["cited_entries"] = cited_entries
        standing["cited_evidence_operations"] = sorted(
            {operation for cited in cited_entries for operation in cited["evidence_operations"]}
        )

    if reasons:
        standing["review_reasons"] = list(dict.fromkeys(reasons))
    return standing


def _version(connection: sqlite3.Connection, entry_id: str) -> int:
    version = 1
    while True:
        row = connection.execute("select entry_id from journal_entries where superseded_by = ?", (entry_id,)).fetchone()
        if row is None:
            return version
        version, entry_id = version + 1, row["entry_id"]


def _own_reasons(connection: sqlite3.Connection, entry_id: str) -> list[str]:
    amendment_types = [
        str(row["amendment_type"])
        for row in connection.execute(
            "select distinct amendment_type from journal_amendments where entry_id = ? order by amendment_type",
            (entry_id,),
        )
    ]
    reasons = [_AMENDMENT_REASONS[kind] for kind in amendment_types if kind in _AMENDMENT_REASONS]
    replaced = connection.execute("select superseded_by from journal_entries where entry_id = ?", (entry_id,)).fetchone()
    if replaced is not None and replaced["superseded_by"] is not None and "superseded" not in reasons:
        reasons.append("superseded")
    return reasons
