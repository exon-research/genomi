"""Separate continuity of the person's source material from continuity of its measurements."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
import sqlite3

from ....runtime.context import load_registry
from ._constants import CLAIM_LIKE_ENTRY_TYPES, JournalError, JsonObject


def record_genome_snapshot(connection: sqlite3.Connection, entry_id: str, agi_snapshot_id: str) -> None:
    connection.execute(
        "insert into journal_entry_genome_snapshots(entry_id, agi_snapshot_id) values (?, ?)",
        (entry_id, agi_snapshot_id),
    )


def record_snapshot_copy(
    connection: sqlite3.Connection, agi_snapshot_id: str, copied_from_agi_snapshot_id: str,
    *, measurements_changed: bool = False,
) -> None:
    """Keep prior copy and correction facts when a notebook returns from another machine."""
    if agi_snapshot_id == copied_from_agi_snapshot_id:
        return
    known = connection.execute(
        "select copied_from_agi_snapshot_id from journal_genome_snapshot_copies where agi_snapshot_id = ?",
        (agi_snapshot_id,),
    ).fetchone()
    if known is None:
        connection.execute(
            "insert into journal_genome_snapshot_copies(agi_snapshot_id, copied_from_agi_snapshot_id) values (?, ?)",
            (agi_snapshot_id, copied_from_agi_snapshot_id),
        )
    elif known[0] != copied_from_agi_snapshot_id:
        raise JournalError("transfer_journal_mismatch", "The carried copy conflicts with the registered snapshot history.")
    if measurements_changed and not connection.execute(
        "select 1 from journal_corrected_measurements where agi_snapshot_id = ?", (agi_snapshot_id,)
    ).fetchone():
        connection.execute("insert into journal_corrected_measurements(agi_snapshot_id) values (?)", (agi_snapshot_id,))


def snapshot_copies(connection: sqlite3.Connection, agi_id: str) -> list[JsonObject]:
    """Read portable history and the migration facts committed with local revisions."""
    origins = {
        row[0]: (row[1], bool(row[2]))
        for row in connection.execute(
            """select c.agi_snapshot_id, c.copied_from_agi_snapshot_id, m.agi_snapshot_id is not null
               from journal_genome_snapshot_copies c
               left join journal_corrected_measurements m using (agi_snapshot_id)"""
        )
    }
    revisions = load_registry()["agi_revisions"]
    for snapshot, revision in revisions.items():
        migration = revision.get("agi_migration")
        if revision.get("agi_id") != agi_id:
            continue
        if not isinstance(migration, dict):
            # A portable index can arrive before either computer has notes.
            # Its verified origin still connects the first later entry to
            # the original snapshot when the notebook travels back.
            origin = revision.get("agi_origin_snapshot_id")
            if origin and origin != snapshot:
                known = origins.get(snapshot)
                if known and known[0] != origin:
                    raise JournalError("transfer_journal_mismatch", "The journal and registered snapshot disagree.")
                changed = bool(revision.get("agi_origin_measurements_changed") or (known and known[1]))
                origins[snapshot] = (origin, changed)
            continue
        previous = migration.get("previous_agi_snapshot_id")
        earlier = revisions.get(previous) if isinstance(previous, str) else None
        if (not earlier or earlier.get("agi_id") != agi_id or previous == snapshot
                or not revision.get("source_content_sha256")
                or earlier.get("source_content_sha256") != revision["source_content_sha256"]):
            continue
        revised = migration.get("revised_measurements")
        origins[snapshot] = (previous, type(revised) is not int or revised != 0)
    return [
        {"agi_snapshot_id": snapshot, "copied_from_agi_snapshot_id": earlier,
         **({"measurements_changed": True} if changed else {})}
        for snapshot, (earlier, changed) in sorted(origins.items())
    ]


@dataclass(frozen=True)
class JournalSnapshots:
    same_source: frozenset[str] = frozenset()
    same_measurements: frozenset[str] = frozenset()
    link_review: dict[str, str] = field(default_factory=dict)
    clinvar_review: Callable[[str], str | None] | None = None
    private_evidence_approved: bool = False

    def current(self, connection: sqlite3.Connection, entry_id: str, snapshot: str) -> bool:
        if snapshot in self.same_measurements:
            return True
        if snapshot not in self.same_source:
            return False
        # A finding can depend on a revised measure even if the author omitted
        # the exact locus. Reports, plans and other notes can stand independently.
        row = connection.execute(
            """select entry_type, exists (
                 select 1 from journal_evidence_links e join journal_link_genomes g using (link_id)
                 where e.entry_id = j.entry_id
               ) from journal_entries j where j.entry_id = ?""", (entry_id,)
        ).fetchone()
        return bool(row and row[0] not in CLAIM_LIKE_ENTRY_TYPES and not row[1])


def clinvar_reviewer(
    connection: sqlite3.Connection,
    genome: JsonObject,
    scope: str,
    scope_id: str,
) -> Callable[[str], str | None]:
    """Recheck only the entries read or cited, once per operation, with the same local release."""
    from ...variant.variant_lookup.clinvar_revision import ClinVarRecheck
    from ._values import _json_loads

    check = ClinVarRecheck(genome)

    @cache
    def review(entry_id: str) -> str | None:
        reason = None
        for payload, digest in connection.execute(
            """select l.linked_payload_json, c.clinvar_digest
               from journal_evidence_links l left join journal_link_clinvar c using (link_id)
               join journal_link_genomes g using (link_id)
               join journal_entries j using (entry_id) join notebooks n using (notebook_id)
               where l.entry_id = ? and n.scope = ? and n.scope_id = ? and g.agi_id = ?
                 and l.operation = 'variant.resolve' and l.input_digest is not null and l.output_digest is not null""",
            (entry_id, scope, scope_id, genome["agi_id"]),
        ):
            result = check.check(_json_loads(payload, {}).get("params"), digest)
            if result == "clinvar_evidence_changed":
                return result
            reason = result or reason
        return reason

    return review


def current_snapshots(connection: sqlite3.Connection, genome: JsonObject) -> JournalSnapshots:
    """Two copies can share an origin. A correction breaks only the measurement path."""
    edges = defaultdict(list)
    for copy in snapshot_copies(connection, str(genome["agi_id"])):
        a, b = copy["agi_snapshot_id"], copy["copied_from_agi_snapshot_id"]
        changed = bool(copy.get("measurements_changed"))
        edges[a].append((b, changed))
        edges[b].append((a, changed))

    def related(*, same_measurements: bool) -> frozenset[str]:
        found = set()
        pending = [str(genome["agi_snapshot_id"])]
        while pending:
            snapshot = pending.pop()
            if snapshot not in found:
                found.add(snapshot)
                pending.extend(parent for parent, changed in edges[snapshot] if not same_measurements or not changed)
        return frozenset(found)

    current = related(same_measurements=True)
    # The entry can be current even though a private result appended to it
    # was recorded from another delivery of the same person's file.
    review = {}
    for entry, snapshot in connection.execute(
        """select l.entry_id, s.agi_snapshot_id from journal_evidence_links l
           join journal_link_genomes g using (link_id)
           join journal_entry_genome_snapshots e using (entry_id)
           left join journal_session_link_snapshots s using (link_id)
           where l.input_digest is not null"""
    ):
        if snapshot is None:
            # The entry pin describes when the author wrote the note. It
            # cannot attest to the revision used by an earlier private call.
            review.setdefault(entry, "private_evidence_snapshot_unverified")
        elif snapshot not in current:
            review[entry] = "private_evidence_from_different_snapshot"
    return JournalSnapshots(related(same_measurements=False), current, review)


def session_snapshots(connection: sqlite3.Connection, scope_id: str, approved: JsonObject | None) -> JournalSnapshots:
    """A session can cite different genomes. Check each private receipt without exposing its identity."""
    current = current_snapshots(connection, approved).same_measurements if approved else frozenset()
    review = {}
    for entry, agi_id, snapshot in connection.execute(
        """select j.entry_id, g.agi_id, s.agi_snapshot_id
           from notebooks n join journal_entries j using (notebook_id)
           join journal_evidence_links l using (entry_id)
           join journal_link_genomes g using (link_id)
           left join journal_session_link_snapshots s using (link_id)
           where n.scope = 'session' and n.scope_id = ? and l.input_digest is not null""",
        (scope_id,),
    ):
        if not approved or agi_id != approved.get("agi_id"):
            review[entry] = "private_evidence_unavailable"
        elif snapshot is None:
            # A historical session may have identified a genome without recording a revision.
            review.setdefault(entry, "private_evidence_snapshot_unverified")
        elif snapshot not in current:
            review.setdefault(entry, "recorded_against_earlier_genome_snapshot")
    return JournalSnapshots(link_review=review)
