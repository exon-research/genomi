"""Carry a genome's journal with a copy of that genome.

Records travel as validated JSON, never as a database file. A restore adds
what the receiving journal lacks and changes nothing it already holds.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable

from ....runtime import context as runtime_context
from ....runtime.private_storage import PRIVATE_FILE_MODE
from ._constants import (
    JOURNAL_DB_NAME,
    JournalError,
    JsonObject,
)
from ._origin import identifies_genomi_result
from ._snapshots import record_genome_snapshot, record_snapshot_copy, snapshot_copies
from ._transfer_contract import LINK_TEXT_FIELDS as _LINK_TEXT_FIELDS
from ._transfer_contract import validate_records as _validate
from ._transfer_links import localize_links
from ._store import (
    _approved_genome,
    _connect,
    _ensure_notebook,
    _init_schema,
)
from ._values import (
    _json_dumps,
    _json_loads,
)



def write_genome_records(destination: Path, *, agi_snapshot_id: str) -> JsonObject:
    """Write the approved genome's journal records for sealing. Nothing is written for an empty journal."""
    genome = _approved_genome()
    if genome.get("agi_snapshot_id") != agi_snapshot_id:
        raise JournalError("approved_active_snapshot_required", "The journal of the approved genome snapshot is required.")
    entries, copies = _genome_records(Path(genome["project_dir"]) / JOURNAL_DB_NAME, str(genome["agi_id"]))
    if entries:
        records = {"agi_snapshot_id": agi_snapshot_id, "entries": entries, "copied_snapshots": copies}
        payload = json.dumps(records, sort_keys=True).encode("utf-8")
        descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, PRIVATE_FILE_MODE)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    return {"journal_entry_count": len(entries)}


def read_genome_records(
    path: Path | None, *, copied_from_agi_snapshot_id: str, replaced: tuple[Path, str] | None = None,
) -> Callable[[tuple[str, str]], JsonObject]:
    """Check carried records now. The returned call merges them into the approved genome's journal.

    The records must belong to the snapshot the incoming index was copied from.
    """
    if path is None:
        return lambda _destination: {"journal_entry_count": 0, "journal_entries_added": 0}
    try:
        records = json.loads(path.read_bytes())
    except (ValueError, OSError) as exc:
        raise JournalError("invalid_transfer_journal", "The carried journal is not readable.") from exc
    _validate(records)
    if records["agi_snapshot_id"] != copied_from_agi_snapshot_id:
        raise JournalError("transfer_journal_mismatch", "The carried journal belongs to another genome snapshot.")

    def keep(destination: tuple[str, str]) -> JsonObject:
        baselines: dict[str, str] = {}
        prior = []
        if replaced:
            prior, _ = _genome_records(replaced[0] / JOURNAL_DB_NAME, replaced[1], local_baselines=baselines)
        localize_links(records["entries"], prior)
        return _merge(records, destination=destination, local_baselines=baselines)

    return keep


def carry_replaced_genome_records(
    replaced_project_dir: Path, replaced_agi_id: str, *, destination: tuple[str, str],
) -> JsonObject:
    """Bring the journal of the index this one replaced into the approved genome's journal.

    Entries keep the snapshot they were written against, so those about records
    the incoming index no longer holds are listed for review.
    """
    baselines: dict[str, str] = {}
    entries, copies = _genome_records(
        Path(replaced_project_dir) / JOURNAL_DB_NAME, replaced_agi_id, local_baselines=baselines,
    )
    if not entries:
        return {"journal_entries_kept_from_replaced_index": 0}
    merged = _merge(
        {"entries": entries, "copied_snapshots": copies}, destination=destination, local_baselines=baselines,
    )
    return {"journal_entries_kept_from_replaced_index": merged["journal_entries_added"]}


def genome_journal_entry_count(project_dir: Path, agi_id: str) -> int:
    """How many journal entries an index's project holds about that genome."""
    return len(_genome_records(Path(project_dir) / JOURNAL_DB_NAME, agi_id)[0])


def _genome_records(
    path: Path, agi_id: str, *, local_baselines: dict[str, str] | None = None,
) -> tuple[list[JsonObject], list[JsonObject]]:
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
        if local_baselines is not None:
            # Comparison digests stay on this computer, outside the portable records.
            local_baselines.update(connection.execute(
                """select c.link_id, c.clinvar_digest from journal_link_clinvar c
                   join journal_evidence_links l using (link_id)
                   join journal_entries e using (entry_id) join notebooks n using (notebook_id)
                   where n.scope = 'genome' and n.scope_id = ?""",
                (agi_id,),
            ))
        copies = snapshot_copies(connection, agi_id)
    return entries, copies


def _entry_record(connection, row) -> JsonObject:
    entry_id = row["entry_id"]
    snapshot = connection.execute(
        "select agi_snapshot_id from journal_entry_genome_snapshots where entry_id = ?", (entry_id,)
    ).fetchone()
    key = connection.execute(
        "select deduplication_key, request_sha256 from journal_entry_keys where entry_id = ?", (entry_id,)
    ).fetchone()
    parallel = connection.execute(
        "select revised_entry_id from journal_parallel_revisions where entry_id = ?", (entry_id,)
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
        "parallel_revision_of": parallel["revised_entry_id"] if parallel else None,
        "deduplication_key": dict(key) if key else None,
        "evidence_links": [
            {
                "link_id": link["link_id"],
                **({"private_evidence": True} if link["private_evidence"] else {}),
                **({"agi_snapshot_id": link["agi_snapshot_id"]} if link["agi_snapshot_id"] else {}),
                **({"transferred_call": True} if link["transferred_call"] else {}),
                "operation": link["operation"],
                **{field: link[field] for field in _LINK_TEXT_FIELDS},
                "linked_payload": _json_loads(link["linked_payload_json"], {}),
                "created_at": link["created_at"],
            }
            for link in connection.execute(
                """
                select l.*, s.agi_snapshot_id, g.agi_id is not null as private_evidence,
                       t.link_id is not null as transferred_call
                from journal_evidence_links l
                left join journal_link_genomes g using (link_id)
                left join journal_transferred_calls t using (link_id)
                left join journal_session_link_snapshots s using (link_id)
                where l.entry_id = ? order by l.rowid
                """, (entry_id,)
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


def _transfer_target(destination: tuple[str, str]) -> JsonObject:
    """Resolve the approved publication independently of the session's current selection."""
    agi_id, snapshot = destination
    with runtime_context.context_authority_lock():
        genome = runtime_context.load_registry()["agis"].get(agi_id)
        if (genome and genome.get("agi_snapshot_id") == snapshot and genome.get("project_dir")
                and runtime_context.agi_access_approved(agi_id)):
            return genome
    raise JournalError("approved_active_snapshot_required", "The restored genome snapshot needs approval.")


def _merge(
    records: JsonObject, *, destination: tuple[str, str], local_baselines: dict[str, str],
) -> JsonObject:
    """Add the records the approved genome's journal lacks. What it already holds stays as it is.

    A link another computer recorded is kept as its pointer: the calls behind it were not completed here.
    """
    genome = _transfer_target(destination)
    added = 0
    with _connect(Path(genome["project_dir"]) / JOURNAL_DB_NAME) as connection:
        _init_schema(connection)
        connection.execute("begin immediate")
        notebook_id = _ensure_notebook(connection, "genome", agi_id=str(genome["agi_id"]))["notebook_id"]

        def lacks(table: str, **key: str) -> bool:
            where = " and ".join(f"{column} = ?" for column in key)
            return connection.execute(f"select 1 from {table} where {where}", tuple(key.values())).fetchone() is None

        # This index is a copy of the snapshot it came from. That fact is the receiver's own.
        if genome.get("agi_origin_snapshot_id"):
            record_snapshot_copy(
                connection, str(genome["agi_snapshot_id"]), str(genome["agi_origin_snapshot_id"]),
                measurements_changed=bool(genome.get("agi_origin_measurements_changed")),
            )
        for copy in records["copied_snapshots"]:
            record_snapshot_copy(
                connection, copy["agi_snapshot_id"], copy["copied_from_agi_snapshot_id"],
                measurements_changed=copy.get("measurements_changed", False),
            )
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
                            link["link_id"], entry_id, link["operation"],
                            *(link[field] for field in _LINK_TEXT_FIELDS),
                            _json_dumps(link["linked_payload"]),
                            link["created_at"],
                        ),
                    )
                    # Only an imported receipt can supply the historical basis for the
                    # original wording. Its digests never become a local completed call.
                    if link.get("transferred_call"):
                        connection.execute(
                            "insert into journal_transferred_calls(link_id) values (?)", (link["link_id"],)
                        )
                    if link.get("private_evidence"):
                        connection.execute(
                            "insert into journal_link_genomes(link_id, agi_id) values (?, ?)",
                            (link["link_id"], str(genome["agi_id"])),
                        )
                        if link.get("agi_snapshot_id"):
                            connection.execute(
                                "insert into journal_session_link_snapshots(link_id, agi_snapshot_id) values (?, ?)",
                                (link["link_id"], link["agi_snapshot_id"]),
                            )
                            if identifies_genomi_result(link) and link["link_id"] in local_baselines:
                                connection.execute(
                                    "insert into journal_link_clinvar(link_id, clinvar_digest) values (?, ?)",
                                    (link["link_id"], local_baselines[link["link_id"]]),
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
            # The other revision is recorded as made in parallel, so both are listed for review.
            if entry["superseded_by"] and lacks("journal_entries", superseded_by=entry["superseded_by"]):
                connection.execute(
                    "update journal_entries set superseded_by = ? where entry_id = ? and superseded_by is null",
                    (entry["superseded_by"], entry_id),
                )
            parallel = [(entry_id, entry["parallel_revision_of"])] if entry["parallel_revision_of"] else []
            if entry["superseded_by"] and lacks("journal_entries", entry_id=entry_id, superseded_by=entry["superseded_by"]):
                parallel.append((entry["superseded_by"], entry_id))
            for revision_id, revised_entry_id in parallel:
                if lacks("journal_parallel_revisions", entry_id=revision_id):
                    connection.execute(
                        "insert into journal_parallel_revisions(entry_id, revised_entry_id) values (?, ?)",
                        (revision_id, revised_entry_id),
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
        # Recheck after waiting for or working on the journal, before committing.
        if _transfer_target(destination)["project_dir"] != genome["project_dir"]:
            raise JournalError("approved_active_snapshot_required", "The restored journal location changed.")
    return {"journal_entry_count": len(records["entries"]), "journal_entries_added": added}
