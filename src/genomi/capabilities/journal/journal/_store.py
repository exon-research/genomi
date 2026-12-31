"""Where each journal lives and the notebook each scope writes to."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

from ....runtime import context as runtime_context
from ....runtime.paths import genomi_data_root
from ....runtime.sealed_sqlite import SealedStoreError, open_sealed_sqlite
from ....runtime.sqlite_support import LONG_WRITE_BUSY_TIMEOUT_SECONDS
from ._constants import (
    JOURNAL_DB_NAME,
    JOURNALS_DIR_NAME,
    NOTEBOOK_PRIVACY_SCOPES,
    NOTEBOOK_TITLES,
    JournalError,
    JsonObject,
)
from ._snapshots import JournalSnapshots, clinvar_reviewer, current_snapshots, session_snapshots
from ._standing_schema import STANDING_SCHEMA
from ._values import _digest, _new_id, _now, _row_dict, _validate_scope


def journal_db_path(scope: str) -> Path:
    selected_scope = _validate_scope(scope)
    if selected_scope == "session":
        return runtime_context.context_path().parent / JOURNAL_DB_NAME
    if selected_scope == "genome":
        return Path(str(_approved_genome()["project_dir"])) / JOURNAL_DB_NAME
    return genomi_data_root() / JOURNALS_DIR_NAME / "projects" / _workspace_scope_id() / JOURNAL_DB_NAME


def _approved_genome() -> JsonObject:
    """The genome journal travels with the genome and opens only with its approval."""
    genome = runtime_context.active_accessible_agi_record()
    if genome is None or not genome.get("project_dir"):
        raise JournalError(
            "active_genome_index_approval_required",
            "Explicit Active Genome Index access approval is required before reading or writing that genome's journal.",
        )
    return genome


def _selected_scopes(scope: str | None) -> list[str]:
    if scope in (None, ""):
        approved = runtime_context.active_accessible_agi_record()
        return ["session", "project", *(["genome"] if approved and approved.get("project_dir") else [])]
    return [_validate_scope(scope)]


def scope_label(scope: str | None) -> str:
    return "_and_".join(_selected_scopes(scope))


def _notebook_entry_rows(
    connection: sqlite3.Connection, scope: str, *, entry_id: str | None = None,
    entry_type: str | None = None, created_by: str | None = None, evidence_operation: str | None = None,
) -> sqlite3.Cursor:
    """Read the named notebook only, newest first, including earlier versions."""
    conditions = ["n.scope = ?", "n.scope_id = ?"]
    params = [scope, _scope_id(scope)]
    for column, value in (("entry_id", entry_id), ("entry_type", entry_type), ("created_by", created_by)):
        if value is not None:
            conditions.append(f"e.{column} = ?")
            params.append(value)
    if evidence_operation is not None:
        conditions.append("e.entry_id in (select entry_id from journal_evidence_links where operation = ?)")
        params.append(evidence_operation)
    return connection.execute(
        f"""
        select e.*, n.scope, n.scope_id from journal_entries e
        join notebooks n using (notebook_id)
        where {" and ".join(conditions)}
        order by e.created_at desc, e.rowid desc
        """,
        params,
    )


@contextlib.contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    """A journal is only ever encrypted on disk, and its key is kept apart from it."""
    from ._sealing import list_earlier_journals_once, seal_listed_journal

    list_earlier_journals_once()
    # A listed earlier journal that could not be sealed when it was listed is sealed when it is next used.
    seal_listed_journal(path)
    try:
        with open_sealed_sqlite(path, lock_timeout_seconds=LONG_WRITE_BUSY_TIMEOUT_SECONDS) as connection:
            yield connection
    except SealedStoreError as exc:
        raise JournalError(exc.code, str(exc)) from exc


def _run_statements(connection: sqlite3.Connection, script: str) -> None:
    """Run each statement on its own. A script run whole would end the work around it."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            connection.execute(statement)
            statement = ""


def _init_schema(connection: sqlite3.Connection) -> None:
    _run_statements(
        connection,
        """
        create table if not exists notebooks (
          notebook_id text primary key,
          scope text not null,
          scope_id text not null,
          title text not null,
          privacy_scope text not null,
          created_at text not null,
          updated_at text not null
        );

        create unique index if not exists notebooks_scope_idx on notebooks(scope, scope_id);

        create table if not exists journal_entries (
          entry_id text primary key,
          notebook_id text not null references notebooks(notebook_id) on delete cascade,
          entry_type text not null,
          title text,
          content text not null,
          decision_status text,
          target_json text not null,
          tags_json text not null,
          created_by text not null,
          created_at text not null,
          updated_at text not null,
          superseded_by text
        );

        create index if not exists journal_entries_notebook_idx on journal_entries(notebook_id, created_at);
        create index if not exists journal_entries_type_idx on journal_entries(entry_type);

        create table if not exists journal_evidence_links (
          link_id text primary key,
          entry_id text not null references journal_entries(entry_id) on delete cascade,
          operation text not null,
          evidence_id text,
          finding_id text,
          coverage_state text,
          input_digest text,
          output_digest text,
          source_url text,
          linked_payload_json text not null,
          created_at text not null
        );

        create table if not exists journal_link_genomes (
          link_id text primary key references journal_evidence_links(link_id) on delete cascade,
          agi_id text not null
        );

        -- A revision of an entry that another copy of this journal revised differently.
        create table if not exists journal_parallel_revisions (
          entry_id text primary key references journal_entries(entry_id) on delete cascade,
          revised_entry_id text not null references journal_entries(entry_id) on delete cascade
        );

        create index if not exists journal_evidence_links_entry_idx on journal_evidence_links(entry_id);
        create index if not exists journal_evidence_links_operation_idx on journal_evidence_links(operation);

        create table if not exists journal_amendments (
          amendment_id text primary key,
          entry_id text not null references journal_entries(entry_id) on delete cascade,
          amendment_type text not null,
          content text not null,
          rationale text,
          created_at text not null
        );

        create index if not exists journal_amendments_entry_idx on journal_amendments(entry_id);
        """
        + STANDING_SCHEMA
    )


def _ensure_notebook(connection: sqlite3.Connection, scope: str, *, agi_id: str | None = None) -> JsonObject:
    scope_id = agi_id if scope == "genome" and agi_id else _scope_id(scope)
    existing = connection.execute(
        "select * from notebooks where scope = ? and scope_id = ?",
        (scope, scope_id),
    ).fetchone()
    if existing is not None:
        return _row_dict(existing)
    now = _now()
    notebook = {
        "notebook_id": _new_id("notebook"),
        "scope": scope,
        "scope_id": scope_id,
        "title": NOTEBOOK_TITLES[scope],
        "privacy_scope": NOTEBOOK_PRIVACY_SCOPES[scope],
        "created_at": now,
        "updated_at": now,
    }
    connection.execute(
        """
        insert into notebooks(notebook_id, scope, scope_id, title, privacy_scope, created_at, updated_at)
        values (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            notebook["notebook_id"],
            notebook["scope"],
            notebook["scope_id"],
            notebook["title"],
            notebook["privacy_scope"],
            notebook["created_at"],
            notebook["updated_at"],
        ),
    )
    return notebook


def _locate_entry(entry_id: str, *, scope: str | None = None) -> tuple[str, Path] | None:
    for selected_scope in _selected_scopes(scope):
        path = journal_db_path(selected_scope)
        if not path.exists():
            continue
        with _connect(path) as connection:
            _init_schema(connection)
            if _notebook_entry_rows(connection, selected_scope, entry_id=entry_id).fetchone() is not None:
                return selected_scope, path
    return None


def _current_agi_snapshots(
    connection: sqlite3.Connection, scope: str, *, agi_record: JsonObject | None,
) -> JournalSnapshots:
    """Read the approved genome's revision relationships once per notebook."""
    if scope not in ("genome", "session"):
        return JournalSnapshots()
    if scope == "genome":
        approved = agi_record or _approved_genome()
        scope_id = str(approved["agi_id"])
        snapshots = current_snapshots(connection, approved)
    else:
        scope_id = _scope_id(scope)
        snapshots = session_snapshots(connection, scope_id, agi_record)
    if agi_record is not None and (scope == "session" or scope_id == agi_record["agi_id"]):
        return replace(
            snapshots, private_evidence_approved=True,
            clinvar_review=clinvar_reviewer(connection, agi_record, scope, scope_id),
        )
    return snapshots


def _notebook_for_entry(connection: sqlite3.Connection, entry_id: str) -> JsonObject:
    row = connection.execute(
        """
        select notebooks.*
        from notebooks
        join journal_entries on journal_entries.notebook_id = notebooks.notebook_id
        where journal_entries.entry_id = ?
        """,
        (entry_id,),
    ).fetchone()
    if row is None:
        raise JournalError("not_found", f"Journal entry not found: {entry_id}")
    return _row_dict(row)


def _scope_id(scope: str) -> str:
    if scope == "session":
        return str(runtime_context.context_scope().get("id") or "session")
    if scope == "genome":
        return str(_approved_genome()["agi_id"])
    return _workspace_scope_id()


def _workspace_scope_id() -> str:
    return "workspace-" + _digest(Path.cwd().expanduser().resolve(strict=False))


def _public_notebook(notebook: JsonObject) -> JsonObject:
    return {
        "notebook_id": notebook.get("notebook_id"),
        "scope": notebook.get("scope"),
        "scope_id": notebook.get("scope_id"),
        "title": notebook.get("title"),
        "privacy_scope": notebook.get("privacy_scope"),
        "created_at": notebook.get("created_at"),
        "updated_at": notebook.get("updated_at"),
    }
