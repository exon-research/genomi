"""Independently scoped research for approved profiles sharing one custom database."""

import json
from pathlib import Path

from genomi.evidence import query_research_findings, record_research_findings
from genomi.operations import OperationError, call_operation
from genomi.runtime import context
from genomi.runtime.paths import shared_evidence_db_path
from genomi.runtime.sqlite_support import connect_sqlite
from tests import test_evidence_updates as fx
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_multi_intake import vcf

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

    def test_summary_uses_selected_profile_after_store_reuse_and_revocation(self):
        first = self.parse_as(fx.GENOME, "First")
        call_operation("research.record", {"scope": "private", "payload": note("mine", 2)})
        call_operation("research.record", {"scope": "shared", "payload": note("shared", 1)})
        self.tool("active_genome_index.classify_genotype_support", **LOCUS)
        second = self.parse_as(fx.OTHER_GENOME, "Second")
        call_operation("research.record", {"scope": "private", "payload": note("theirs", 3)})
        self.tool("active_genome_index.classify_genotype_support", **LOCUS)
        self.tool("active_genome_index.select_user", nickname="First")
        self.tool("active_genome_index.revoke_access", agi_id=second)
        evidence = self.tool("active_genome_index.summarize")["evidence"]
        self.assertNotIn(second, json.dumps(evidence))
        self.assertEqual(evidence["metadata"]["run_sample_slug"], first)
        self.assertEqual(evidence["tables"]["research_findings"], 2)
        self.assertEqual(evidence["tables"]["genotype_support"], 1)

    def test_shared_reads_filter_linked_findings_before_the_limit(self):
        empty = call_operation("research.query", GENE)
        self.assertEqual((empty["query"]["scope"], empty["count"]), ("shared", 0))
        shared = shared_evidence_db_path()
        record_research_findings(shared, note("linked", 2, finding_id="same"))
        default = call_operation("research.search", {"query": "fragment"})
        self.assertEqual([row["finding"]["summary"] for row in default["records"]], ["linked"])
        record_research_findings(self.db, [
            note("local", 1, finding_id="other"),
            note("personal", 3, finding_id="same", scope="private"),
        ])
        record_research_findings(self.db, note("other owner", 4, scope="private"), research_agi_id="synthetic-owner")
        with connect_sqlite(self.db) as db:
            db.execute("insert into metadata values ('shared_evidence_db', ?)", (json.dumps(str(shared)),))

        page = call_operation("research.query", {**GENE, "db": self.db, "scope": "shared", "limit": 1})
        self.assertEqual([row["finding"]["summary"] for row in page["records"]], ["linked"])
        self.assertEqual(page["freshness"]["latest_source_accessed_at"], "2026-01-02")
        mixed = call_operation("research.query", {**GENE, "db": self.db})
        self.assertEqual([row["finding"]["summary"] for row in mixed["records"]], ["personal", "linked", "local"])
        results = call_operation("research.search", {"db": self.db, "scope": "shared", "query": "fragment"})
        self.assertEqual({row["finding"]["summary"] for row in results["records"]}, {"linked", "local"})

    def test_research_search_requires_a_positive_page_size(self):
        for limit in (-1, 0):
            with self.subTest(limit=limit):
                params = {"query": "sunstone", "scope": "shared", "limit": limit}
                rejected = self.tool("research.search", **params, error=True)
                self.assertEqual(rejected["error"], "invalid_params")
                with self.assertRaises(OperationError) as error:
                    call_operation("research.search", params)
                self.assertEqual(error.exception.code, "invalid_params")

    def test_search_keeps_exact_words_alongside_irregular_and_short_stems(self):
        words = ("allergies", "allergy", "cats", "cat", "catalog")
        notes = [note(word, 1, finding_id=f"citation-{index}") for index, word in enumerate(words)]
        call_operation("research.record", {"db": self.db, "scope": "shared", "payload": notes, "sync_shared": False})
        for query, stem in (("allergies", "allergy"), ("cats", "cat")):
            with self.subTest(query=query):
                result = call_operation("research.search", {"db": self.db, "scope": "shared", "query": query})
                self.assertEqual(result["retrieval"]["matched_count"], 2)
                self.assertEqual({row["finding"]["summary"] for row in result["records"]}, {query, stem})

    def test_search_counts_and_expansion_hits_cover_the_entire_selected_scope(self):
        self.parse_as(fx.GENOME, "First")
        shared = [note("sunstone", 1, finding_id=f"citation-{index}") for index in range(51)]
        shared.append(note("riverbed", 1, finding_id="other"))
        call_operation("research.record", {"db": self.db, "scope": "shared", "payload": shared, "sync_shared": False})
        call_operation("research.record", {"scope": "private", "payload": note("firgrove", 2)})
        result = call_operation("research.search", {
            "db": self.db, "scope": "shared", "query": "sunstone", "limit": 1,
            "semantic_context": {"raw_query": "sunstone", "host_expansions": ["riverbed", "firgrove"]},
        })
        self.assertEqual([r["finding"]["summary"] for r in result["records"]], ["sunstone"])
        with self.subTest("coverage"):
            self.assertEqual(result["retrieval"]["matched_count"], 52)
        with self.subTest("expansions"):
            terms = result["semantic_context"]
            self.assertEqual({t["text"]: t["matched_records"] for t in terms["term_matches"]},
                             {"riverbed": [{"scope": "shared", "finding_id": "other"}]})
            self.assertEqual([t["text"] for t in terms["term_misses"]], ["firgrove"])

    def test_mixed_search_keeps_shared_and_private_records_with_the_same_identifier(self):
        self.parse_as(fx.GENOME, "First")
        call_operation("research.record", {"scope": "shared", "payload": note("sunstone", 1, finding_id="a")})
        call_operation("research.record", {"scope": "private", "payload": note("riverbed", 2, finding_id="a")})
        for query, wanted in (("riverbed", {"private"}), ("sunstone", {"shared"}), ("fragment", {"private", "shared"})):
            result = call_operation("research.search", {"db": self.db, "query": query})
            self.assertEqual({r["scope"] for r in result["records"]}, wanted)
            self.assertEqual([r["finding_id"] for r in result["records"]], ["a"] * len(wanted))

        result = call_operation("research.search", {
            "db": self.db, "query": "local", "semantic_context": {"host_expansions": ["fragment"]},
        })
        match = next(r for r in result["semantic_context"]["term_matches"] if r["text"] == "fragment")
        self.assertEqual({(r["scope"], r["finding_id"]) for r in match["matched_records"]}, {("shared", "a"), ("private", "a")})

    def test_resolving_a_corrected_public_citation_does_not_revive_the_superseded_copy(self):
        first = self.parse_as(fx.GENOME, "First")
        for extra, summary in (({"db": self.db}, "first version"), ({}, "corrected version")):
            call_operation("research.record", {
                **extra, "scope": "shared", "payload": note(summary, 1, target={"type": "variant", **LOCUS}),
            })
        for params in ({"agi_id": first}, {"include_active_genome_index": False, "db": self.db}):
            answer = call_operation("variant.resolve", {**params, **LOCUS})
            rows = answer["public_context"]["reviewed_research"]
            self.assertEqual([r["finding_summary"] for r in rows], ["corrected version"])

    def test_newest_synced_correction_wins_in_either_store(self):
        self.parse_as(fx.GENOME, "First")
        for target, text in (({"db": self.db}, "earlier"), ({}, "amended"), ({"db": self.db, "sync_shared": False}, "newer")):
            call_operation("research.record", {**target, "scope": "shared", "payload": note(text, 1, finding_id="common")})
            records = call_operation("research.query", {**GENE, "db": self.db})["records"]
            self.assertEqual([r["finding"]["summary"] for r in records], [text])

    def test_batch_counts_updates_to_a_repeated_identifier(self):
        self.parse_as(fx.GENOME, "First")
        result = call_operation("research.record", {"scope": "private", "payload": [note("first", 1), note("second", 2)]})
        self.assertEqual((result["inserted_findings"], result["updated_findings"]), (1, 1))
        records = call_operation("research.query", {**GENE, "scope": "private"})["records"]
        self.assertEqual([r["finding"]["summary"] for r in records], ["second"])

    def test_private_gene_follow_up_and_mixed_variant_read_keep_selected_build(self):
        source = vcf(self.genomi_home.parent / "old.vcf", "1 1000 rs1 A G . PASS . GT:DP:GQ 0/1:30:60", build="GRCh37")
        self.tool("genomi.parse_source", source=source["path"], genome_build="GRCh37", db=self.db)
        written = call_operation("research.record", {"scope": "private", "payload": note("personal", 1)})
        action = written["evidence_options"][0]
        self.assertEqual(action["target"]["genome_build"], "GRCh37")
        self.assertIn("personal", json.dumps(self.tool(action["available_operation"], **action["target"])))
        for scope in ("shared", "private"):
            call_operation("research.record", {
                "scope": scope, "payload": note(scope, 1, target={"type": "variant", **LOCUS}),
            })
        result = call_operation("research.query", {"target_type": "variant", **LOCUS, "db": self.db})
        self.assertEqual([r["scope"] for r in result["records"]], ["private"])
