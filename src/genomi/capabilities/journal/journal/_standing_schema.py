"""The tables that hold an entry's standing: citations, revisions, keys and genome snapshots."""

from __future__ import annotations

APPEND_ONLY_TABLES = {
    "journal_evidence_links": ("link_id",),
    "journal_link_genomes": ("link_id",),
    "journal_link_clinvar": ("link_id",),
    "journal_transferred_calls": ("link_id",),
    "journal_session_link_snapshots": ("link_id",),
    "journal_parallel_revisions": ("entry_id",),
    "journal_amendments": ("amendment_id",),
    "journal_entry_citations": ("entry_id", "cited_entry_id"),
    "journal_entry_genome_snapshots": ("entry_id",),
    "journal_genome_snapshot_copies": ("agi_snapshot_id",),
    "journal_corrected_measurements": ("agi_snapshot_id",),
    "journal_entry_keys": ("notebook_id", "deduplication_key"),
}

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
create table if not exists journal_transferred_calls (
  link_id text primary key references journal_evidence_links(link_id)
) without rowid;

create table if not exists journal_session_link_snapshots (
  link_id text primary key references journal_link_genomes(link_id),
  agi_snapshot_id text not null
) without rowid;

create table if not exists journal_link_clinvar (
  link_id text primary key references journal_link_genomes(link_id),
  clinvar_digest text not null
) without rowid;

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

create table if not exists journal_corrected_measurements (
  agi_snapshot_id text primary key references journal_genome_snapshot_copies(agi_snapshot_id)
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

create trigger if not exists journal_entries_successor_is_valid
before update of superseded_by on journal_entries
when new.superseded_by is null
  or exists (select 1 from journal_entries as other where other.superseded_by = new.superseded_by)
  or not exists (
    select 1 from journal_entries as successor
    where successor.entry_id = new.superseded_by
      and successor.entry_id != old.entry_id
      and successor.entry_type = old.entry_type
      and successor.notebook_id = old.notebook_id
      and successor.superseded_by is not old.entry_id
  )
begin select raise(abort, 'journal_records_are_append_only'); end;

create trigger if not exists journal_entries_are_written_once
before insert on journal_entries
when exists (select 1 from journal_entries where entry_id = new.entry_id)
begin select raise(abort, 'journal_records_are_append_only'); end;

create trigger if not exists notebooks_keep_identity
before update of notebook_id, scope, scope_id on notebooks
begin select raise(abort, 'journal_records_are_append_only'); end;

create trigger if not exists notebooks_are_kept
before delete on notebooks
begin select raise(abort, 'journal_records_are_append_only'); end;

create trigger if not exists journal_entries_keep_content
before update of {entry_columns} on journal_entries
begin select raise(abort, 'journal_records_are_append_only'); end;

create trigger if not exists journal_entries_are_kept
before delete on journal_entries
begin select raise(abort, 'journal_records_are_append_only'); end;
""".format(entry_columns=", ".join(ENTRY_CONTENT_COLUMNS)) + "".join(
    f"""
create trigger if not exists {table}_are_written_once
before insert on {table}
when exists (select 1 from {table} where {" and ".join(f"{column} = new.{column}" for column in key)})
begin select raise(abort, 'journal_records_are_append_only'); end;

create trigger if not exists {table}_keep_content
before update on {table}
begin select raise(abort, 'journal_records_are_append_only'); end;

create trigger if not exists {table}_are_kept
before delete on {table}
begin select raise(abort, 'journal_records_are_append_only'); end;
"""
    for table, key in APPEND_ONLY_TABLES.items()
)
