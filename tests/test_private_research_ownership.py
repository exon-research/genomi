"""Independently scoped research for approved profiles sharing one custom database."""

import json
from pathlib import Path

from genomi.evidence import query_research_findings, record_research_findings
from genomi.operations import call_operation
from genomi.runtime import context
from genomi.runtime.paths import shared_evidence_db_path
from genomi.runtime.sqlite_support import connect_sqlite
from tests import test_evidence_updates as fx
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

GENE = {"target_type": "gene", "gene": "GENEA"}
LOCUS = {"chrom": "1", "pos": 1000, "ref": "A", "alt": "G"}


def note(summary, day, **extra):
    # Deliberately identical target, citation, and text. The annotation belongs to its author.
    return {
        "target": {"type": "gene", "gene": "GENEA"},
        "source": {"title": "Synthetic citation", "url": "https://example.test/item",
                   "accessed_at": f"2026-01-{day:02}"},
        "finding": {"text": "evidence fragment", "summary": summary},
        **extra,
    }


class ResearchOwnerTests(McpTrajectoryMixin, fx.EvidenceUpdateTestCase):
    def setUp(self):
        super().setUp()
        self.db = str(self.genomi_home / "combined.sqlite")

    def parse_as(self, source, name):
        self.tool("genomi.parse_source", source=str(source), user_nickname=name, db=self.db)
        return context.active_agi_record()["agi_id"]

    def test_selection_precedes_retrieval_limit_and_owner_comes_from_session(self):
        first = self.parse_as(fx.GENOME, "First")
        a = call_operation("research.record", {"scope": "private", "payload": note("firgrove", 1)})
        b_id = self.parse_as(fx.OTHER_GENOME, "Second")
        path = Path(self.genomi_home) / "note.json"
        path.write_text(json.dumps(note("seacliff", 3, research_agi_id=first)), encoding="utf-8")
        b = call_operation("research.record", {"scope": "private", "input": str(path)})
        shared = call_operation("research.record", {
            "db": self.db, "scope": "shared", "payload": note("common", 2), "sync_shared": False,
        })
        self.assertEqual(len({r["findings"][0]["finding_id"] for r in (a, b, shared)}), 3)
        self.assertEqual(query_research_findings(shared_evidence_db_path(), **GENE)["count"], 0)
        for uid, name, mine, other in (
            (first, "First", "firgrove", "seacliff"), (b_id, "Second", "seacliff", "firgrove")
        ):
            self.tool("active_genome_index.select_user", nickname=name)
            for tool, target in (("research.query", GENE), ("research.search", {"query": "evidence"})):
                data = call_operation(tool, {**target, "scope": "private", "limit": 1})
                self.assertEqual(data["count"], 1)
                self.assertEqual(data["records"][0]["finding"]["summary"], mine)
                self.assertNotIn("research_agi_id", json.dumps(data))
            packet = call_operation("research.build_target_packet", {**GENE, "db": self.db})
            self.assertEqual(packet["stored_research"]["count"], 2)
            self.assertIn(mine, json.dumps(packet))
            self.assertNotIn(other, json.dumps(packet))
            result = self.tool("variant.gather_gene_context", gene="GENEA", agi_id=uid)
            self.assertIn(mine, json.dumps(result))
            self.assertNotIn(other, json.dumps(result))
        context.revoke_agi_access(agi_id=first)
        self.assertEqual(call_operation("research.search", {"query": "firgrove", "scope": "private"})["count"], 0)
        again = call_operation("research.record", {"scope": "private", "payload": note("updated", 4)})
        self.assertEqual(again["updated_findings"], 1)
        self.assertEqual(again["findings"][0]["finding_id"], b["findings"][0]["finding_id"])
        self.assertEqual(call_operation("research.query", {**GENE, "scope": "private"})["count"], 1)

    def test_conflicting_identifier_cannot_override_a_private_row_or_partially_apply_a_batch(self):
        self.parse_as(fx.GENOME, "First")
        call_operation("research.record", {"scope": "private", "payload": note("unchanged", 2, finding_id="pinned")})
        self.parse_as(fx.OTHER_GENOME, "Second")
        for scope in ("private", "shared"):
            with self.assertRaisesRegex(ValueError, "identifier"):
                record_research_findings(self.db, [
                    dict(note("other", 3, finding_id="different"), scope=scope),
                    dict(note("overwrite", 3, finding_id="pinned"), scope=scope),
                ], research_agi_id=context.active_agi_record()["agi_id"])
        self.assertEqual(call_operation("research.query", {**GENE, "scope": "private"})["count"], 0)
        self.assertEqual(query_research_findings(self.db, **GENE, scope="shared")["count"], 0)
        self.tool("active_genome_index.select_user", nickname="First")
        records = call_operation("research.query", {**GENE, "scope": "private"})["records"]
        self.assertEqual([r["finding"]["summary"] for r in records], ["unchanged"])

    def test_old_unassigned_private_notes_are_preserved_without_inventing_an_owner(self):
        record_research_findings(self.db, [dict(note("unassigned", 1), scope="private"), note("common", 2)])
        with connect_sqlite(self.db) as db:
            db.execute("alter table research_findings drop column research_agi_id")
        uid = self.parse_as(fx.GENOME, "First")
        self.assertEqual(call_operation("research.query", {**GENE, "scope": "private"})["count"], 0)
        record = self.tool("variant.gather_gene_context", gene="GENEA", agi_id=uid)
        self.assertNotIn("unassigned", json.dumps(record))
        self.assertIn("common", json.dumps(record))
        with connect_sqlite(self.db) as db:
            row = db.execute("select finding_summary, research_agi_id from research_findings where research_scope='private'").fetchone()
        self.assertEqual(tuple(row), ("unassigned", None))

    def test_public_lookup_does_not_include_private_annotations_in_a_mixed_store(self):
        self.parse_as(fx.GENOME, "First")
        for scope, title in (("shared", "sharedplace"), ("private", "privateplace")):
            payload = {**note(title, 2), "target": {"type": "variant", **LOCUS}}
            call_operation("research.record", {"scope": scope, "payload": payload, "db": self.db, "sync_shared": False})
        lookup = self.tool("variant.resolve", **LOCUS, db=self.db, include_active_genome_index=False)
        self.assertIn("sharedplace", json.dumps(lookup))
        self.assertNotIn("privateplace", json.dumps(lookup))
        personal = self.tool("variant.gather_allele_context", **LOCUS)
        self.assertIn("sharedplace", json.dumps(personal))
        self.assertIn("privateplace", json.dumps(personal))
