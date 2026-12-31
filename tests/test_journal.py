from __future__ import annotations

import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from genomi.capabilities.journal import journal
from genomi.capabilities.journal.journal import _store as journal_store
from genomi.operations import OperationError, call_operation, list_operations
from genomi.operations.registry.errors import JsonObject
from genomi.runtime import context as runtime_context
from tests.support.journal_links import ran


class JournalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._home_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._home_tmp.cleanup)
        self._cwd_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._cwd_tmp.cleanup)
        self._previous_cwd = os.getcwd()
        os.chdir(self._cwd_tmp.name)
        self.addCleanup(os.chdir, self._previous_cwd)
        self.genomi_home = Path(self._home_tmp.name) / "genomi-home"
        self._env = mock.patch.dict(
            os.environ,
            {
                "GENOMI_HOME": str(self.genomi_home),
                "GENOMI_CONTEXT": "",
                "GENOMI_SESSION_ID": "",
                "GENOMI_MCP_BACKGROUND": "0",
                **{name: "" for name in runtime_context.AGENT_SESSION_ENVS},
            },
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def approve_agi_access(self) -> None:
        vcf = Path("journal-sample.vcf")
        if not vcf.exists():
            vcf.write_text(
                "##fileformat=VCFv4.2\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n",
                encoding="utf-8",
            )
        if not call_operation("genomi.describe_context").get("active_agi_id"):
            call_operation("genomi.parse_source", {"source": str(vcf)})
        call_operation(
            "active_genome_index.approve_access",
            {"approved_by_user": True, "reason": "test approved Active Genome Index access"},
        )

    def test_appending_session_and_project_entries_creates_notebooks(self) -> None:
        session = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "observation",
                "content": "APOE evidence needs a source refresh.",
                "tags": ["apoe", "triage"],
                "target": {"gene": "APOE"},
            },
        )
        project = call_operation(
            "journal.append_entry",
            {
                "scope": "project",
                "entry_type": "plan",
                "content": "Use public target evidence before any report wording.",
                "tags": ["workflow"],
            },
        )

        self.assertEqual(session["notebook"]["scope"], "session")
        self.assertEqual(project["notebook"]["scope"], "project")
        self.assertEqual(session["entry"]["decision_status"], "unresolved")
        self.assertEqual(session["warnings"], ["claim_like_entry_without_identified_genomi_evidence:decision_status_set_unresolved"])
        self.assertTrue(session["entry"]["entry_id"].startswith("entry_"))
        self.assertTrue(project["entry"]["entry_id"].startswith("entry_"))

    def test_evidence_links_preserve_traceability_fields(self) -> None:
        created = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "decision",
                "content": "Use the GWAS Catalog comparator for the LDL variant question.",
                "decision_status": "supported",
                "evidence_links": [
                    {
                        **ran("gwas.compare_variant_associations", "GCST-1", phenotype="LDL cholesterol", variants=["rs7412"]),
                        "coverage_state": "covered",
                        "source_url": "https://example.test/gwas",
                    }
                ],
            },
        )

        linked = call_operation(
            "journal.append_entry",
            {
                "entry_id": created["entry"]["entry_id"],
                "evidence_links": [
                    {
                        "operation": "research.build_target_packet",
                        "evidence_id": "packet-1",
                        "finding_id": "finding-1",
                        "coverage_state": "partial",
                    }
                ],
            },
        )

        by_operation = {link["operation"]: link for link in linked["entry"]["evidence_links"]}
        self.assertEqual(by_operation["gwas.compare_variant_associations"]["evidence_id"], "GCST-1")
        self.assertEqual(by_operation["gwas.compare_variant_associations"]["coverage_state"], "covered")
        self.assertEqual(by_operation["research.build_target_packet"]["finding_id"], "finding-1")
        # The journal writes a link's digests itself, from the call the link's params match.
        from genomi.runtime.context.session_calls import call_sha256

        matched = by_operation["gwas.compare_variant_associations"]
        params = {"phenotype": "LDL cholesterol", "variants": ["rs7412"]}
        self.assertEqual(matched["linked_payload"]["params"], params)
        self.assertEqual(matched["input_digest"], call_sha256("gwas.compare_variant_associations", params))
        self.assertRegex(matched["output_digest"], "^[0-9a-f]{64}$")
        self.assertNotIn("host_supplied", matched)
        # A pointer with no matched call is kept, marked as the host's own.
        self.assertIs(by_operation["research.build_target_packet"]["host_supplied"], True)
        self.assertNotIn("input_digest", by_operation["research.build_target_packet"])
        for link, code in (
            ({"operation": "variant.resolve", "params": {"rsid": "rs1"}}, "evidence_link_call_not_completed_in_this_session"),
            ({"operation": "variant.resolve", "output_digest": "1" * 64}, "invalid_params"),
        ):
            with self.assertRaises(OperationError) as raised:
                call_operation("journal.append_entry", {"entry_id": created["entry"]["entry_id"], "evidence_links": [link]})
            self.assertEqual(raised.exception.code, code)

    def test_project_journal_rejects_private_sample_evidence_links(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation(
                "journal.append_entry",
                {
                    "scope": "project",
                    "entry_type": "observation",
                    "content": "Sample callability was checked.",
                    "evidence_links": [
                        ran("active_genome_index.classify_genotype_support", "sample-support-1")
                    ],
                },
            )
        self.assertEqual(raised.exception.code, "private_evidence_not_allowed")

    def test_session_private_links_require_approval(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation(
                "journal.append_entry",
                {
                    "scope": "session",
                    "entry_type": "observation",
                    "content": "Sample callability was checked.",
                    "evidence_links": [{"operation": "active_genome_index.classify_genotype_support"}],
                },
            )
        self.assertEqual(raised.exception.code, "active_genome_index_approval_required")

        self.approve_agi_access()
        result = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "observation",
                "content": "Sample callability was checked.",
                "evidence_links": [ran("active_genome_index.classify_genotype_support", "support-1")],
            },
        )
        self.assertEqual(result["entry"]["evidence_links"][0]["evidence_id"], "support-1")

    def _write_vcf(self, name: str, sample: str) -> Path:
        vcf = Path(name)
        vcf.write_text(
            "##fileformat=VCFv4.2\n"
            f"#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t{sample}\n"
            "1\t1000\trs1\tA\tG\t50\tPASS\t.\tGT\t0/1\n",
            encoding="utf-8",
        )
        return vcf.resolve()

    def _append_genome_finding(self, content: str, evidence_id: str) -> JsonObject:
        return call_operation(
            "journal.append_entry",
            {
                "scope": "genome",
                "entry_type": "observation",
                "content": content,
                "evidence_links": [ran("active_genome_index.classify_genotype_support", evidence_id)],
            },
        )

    def test_genome_journal_carries_an_investigation_into_a_later_chat(self) -> None:
        source = self._write_vcf("genome-one.vcf", "ONE")
        with mock.patch.dict(os.environ, {"GENOMI_SESSION_ID": "first-chat"}):
            agi_id = call_operation("genomi.parse_source", {"source": str(source)})["active_genome_index"]["agi_id"]
            written = self._append_genome_finding("Heterozygous at rs1 with passing support.", "support-rs1")
            self.assertEqual(written["journal_scope"], "genome")
            self.assertEqual(written["notebook"]["scope_id"], agi_id)
            self.assertEqual(written["notebook"]["privacy_scope"], "genome_private_notes")

        with mock.patch.dict(os.environ, {"GENOMI_SESSION_ID": "later-chat"}):
            before_approval = call_operation("journal.summarize")
            self.assertEqual(before_approval["scope"], "session_and_project")
            self.assertEqual(before_approval["entry_count"], 0)
            with self.assertRaises(OperationError) as raised:
                call_operation("journal.summarize", {"scope": "genome"})
            self.assertEqual(raised.exception.code, "active_genome_index_approval_required")

            call_operation("active_genome_index.approve_access", {"approved_by_user": True, "agi_id": agi_id})
            resumed = call_operation("journal.summarize")
            self.assertEqual(resumed["scope"], "session_and_project_and_genome")
            self.assertEqual(resumed["entry_count"], 1)
            found = call_operation("journal.search_entries", {"scope": "genome", "text": "heterozygous"})
            self.assertEqual(found["entries"][0]["content"], "Heterozygous at rs1 with passing support.")
            self.assertEqual(found["entries"][0]["evidence_links"][0]["evidence_id"], "support-rs1")

            amended = call_operation(
                "journal.append_entry",
                {"entry_id": found["entries"][0]["entry_id"], "content": "Confirmed in a second chat.", "amendment_type": "note"},
            )
            self.assertEqual(amended["journal_scope"], "genome")

    def test_each_genome_keeps_its_own_journal(self) -> None:
        first = self._write_vcf("genome-one.vcf", "ONE")
        second = self._write_vcf("genome-two.vcf", "TWO")
        call_operation("genomi.parse_source", {"source": str(first)})
        self._append_genome_finding("Finding about the first genome.", "first-support")
        call_operation("genomi.parse_source", {"source": str(second)})
        self._append_genome_finding("Finding about the second genome.", "second-support")

        entries = call_operation("journal.search_entries", {"scope": "genome"})["entries"]
        self.assertEqual([entry["content"] for entry in entries], ["Finding about the second genome."])

    def test_a_chat_note_shows_genome_evidence_only_while_that_genome_is_the_approved_one(self) -> None:
        first = self._write_vcf("genome-one.vcf", "ONE")
        second = self._write_vcf("genome-two.vcf", "TWO")
        first_id = call_operation("genomi.parse_source", {"source": str(first)})["active_genome_index"]["agi_id"]
        link = ran("active_genome_index.classify_genotype_support", "first-support")
        call_operation("journal.append_entry", {
            "scope": "session", "entry_type": "observation", "content": "Seen in the first genome.", "evidence_links": [link],
        })

        def session_link() -> dict:
            return call_operation("journal.search_entries", {"scope": "session"})["entries"][0]["evidence_links"][0]

        self.assertEqual(session_link()["evidence_id"], "first-support")
        call_operation("genomi.parse_source", {"source": str(second)})
        self.assertTrue(call_operation("genomi.describe_context")["active_genome_index_access"]["approved"])
        self.assertEqual(session_link().get("private_evidence_omitted"), True)
        self.assertNotIn("evidence_id", session_link())

        call_operation("active_genome_index.approve_access", {"approved_by_user": True, "agi_id": first_id})
        self.assertEqual(session_link()["evidence_id"], "first-support")

    def test_two_chats_that_share_a_folder_keep_separate_session_journals(self) -> None:
        folder = Path(self._cwd_tmp.name) / "contexts"
        folder.mkdir()
        entry_ids = {}
        for chat in ("one", "two"):
            with mock.patch.dict(os.environ, {"GENOMI_CONTEXT": str(folder / f"{chat}.json")}):
                entry_ids[chat] = call_operation("journal.append_entry", {
                    "scope": "session", "entry_type": "plan", "content": f"Plan of chat {chat}.",
                })["entry"]["entry_id"]
        with mock.patch.dict(os.environ, {"GENOMI_CONTEXT": str(folder / "two.json")}):
            self.assertEqual(journal.journal_db_path("session").parent, folder)
            found = call_operation("journal.search_entries", {"scope": "session"})["entries"]
            self.assertEqual([entry["content"] for entry in found], ["Plan of chat two."])
            self.assertEqual(call_operation("journal.summarize", {"scope": "session"})["entry_count"], 1)
            with self.assertRaises(OperationError) as raised:
                call_operation("journal.append_entry", {"entry_id": entry_ids["one"], "content": "A note from chat two."})
            self.assertEqual(raised.exception.code, "not_found")

    def test_a_changed_source_file_keeps_its_notes_and_lists_them_for_review(self) -> None:
        source = self._write_vcf("genome.vcf", "ONE")
        call_operation("genomi.parse_source", {"source": str(source)})
        self._append_genome_finding("Finding in the first delivery.", "first-support")
        report = call_operation("journal.append_entry", {
            "scope": "genome", "entry_type": "patient_report", "content": "Mother had early cataracts.",
        })["entry"]

        self._write_vcf("genome.vcf", "TWO")
        parsed = call_operation("genomi.parse_source", {"source": str(source)})
        self.assertEqual(parsed["journal_entries_kept_from_earlier_index"], 2)
        summary = call_operation("journal.summarize", {"scope": "genome"})
        self.assertEqual(summary["entry_count"], 2)
        self.assertEqual(summary["entries_to_review_count"], 2)
        kept = {entry["content"]: entry for entry in call_operation("journal.search_entries", {"scope": "genome"})["entries"]}
        self.assertEqual(kept["Mother had early cataracts."]["entry_id"], report["entry_id"])
        for entry in kept.values():
            self.assertFalse(entry["genome_snapshot"]["is_current"])
            self.assertEqual(entry["review_reasons"], ["recorded_against_earlier_genome_snapshot"])

        self._append_genome_finding("Finding in the second delivery.", "second-support")
        again = call_operation("genomi.parse_source", {"source": str(source)})
        self.assertNotIn("journal_entries_kept_from_earlier_index", again)
        after = call_operation("journal.summarize", {"scope": "genome"})
        self.assertEqual((after["entry_count"], after["entries_to_review_count"]), (3, 2))

    def test_notes_do_not_follow_a_source_path_to_another_person_or_an_unapproved_chat(self) -> None:
        source = self._write_vcf("genome.vcf", "ALICE")
        call_operation("genomi.parse_source", {"source": str(source), "user_nickname": "Alice"})
        call_operation("journal.append_entry", {
            "scope": "genome", "entry_type": "patient_report", "content": "Mother had early cataracts.",
        })

        # Another person's file at the same path, in another chat.
        self._write_vcf("genome.vcf", "BOB")
        with mock.patch.dict(os.environ, {"GENOMI_SESSION_ID": "chat-two"}):
            other = call_operation("genomi.parse_source", {"source": str(source), "user_nickname": "Bob"})
            self.assertNotIn("journal_entries_kept_from_earlier_index", other)
            self.assertNotIn("earlier_index_journal_not_kept", str(other))
            self.assertEqual(call_operation("journal.search_entries", {"scope": "genome"})["entries"], [])

        # The same person's changed file, in a chat that has not approved the earlier index.
        self._write_vcf("genome.vcf", "ALICE-AGAIN")
        with mock.patch.dict(os.environ, {"GENOMI_SESSION_ID": "chat-three"}):
            parsed = call_operation("genomi.parse_source", {"source": str(source), "user_nickname": "Alice"})
            self.assertNotIn("journal_entries_kept_from_earlier_index", parsed)
            held_back = [warning for warning in parsed["warnings"] if warning["code"].startswith("earlier_index_journal_not_kept")]
            self.assertEqual(
                [warning["code"] for warning in held_back],
                ["earlier_index_journal_not_kept:ask_user_to_approve_earlier_index_then_parse_again"],
            )
            self.assertEqual(call_operation("journal.search_entries", {"scope": "genome"})["entries"], [])
            call_operation("active_genome_index.approve_access", {"approved_by_user": True, "agi_id": held_back[0]["earlier_agi_id"]})
            again = call_operation("genomi.parse_source", {"source": str(source), "user_nickname": "Alice"})
            self.assertEqual(again["journal_entries_kept_from_earlier_index"], 1)
            kept = call_operation("journal.search_entries", {"scope": "genome"})["entries"]
            self.assertEqual([entry["content"] for entry in kept], ["Mother had early cataracts."])

    def test_notes_follow_an_index_extended_with_more_of_the_same_persons_files(self) -> None:
        from tests.test_multi_intake import delivery, group

        calls, copy_number, _events = delivery()
        call_operation("genomi.parse_source", {"source": calls["path"], "storage_mode": "complete"})
        base = runtime_context.active_agi_record()
        call_operation("journal.append_entry", {"scope": "genome", "entry_type": "patient_report", "content": "Ferritin 640."})
        extended = call_operation("genomi.parse_source", {
            "source": {**group(copy_number), "base_agi_snapshot_id": base["agi_snapshot_id"]}, "storage_mode": "complete",
        })
        self.assertNotEqual(runtime_context.active_agi_record()["agi_id"], base["agi_id"])
        self.assertEqual(extended["journal_entries_kept_from_earlier_index"], 1)
        kept = call_operation("journal.search_entries", {"scope": "genome"})["entries"]
        self.assertEqual([entry["content"] for entry in kept], ["Ferritin 640."])

    def test_removing_a_genome_removes_its_journal(self) -> None:
        source = self._write_vcf("genome-one.vcf", "ONE")
        agi_id = call_operation("genomi.parse_source", {"source": str(source)})["active_genome_index"]["agi_id"]
        self._append_genome_finding("Finding about the genome.", "support")
        journal_path = journal.journal_db_path("genome")
        self.assertTrue(journal_path.is_file())
        self.assertEqual(stat.S_IMODE(journal_path.stat().st_mode), 0o600)

        call_operation("active_genome_index.remove", {"agi_id": agi_id, "confirmed_by_user": True})
        self.assertFalse(journal_path.exists())

    def test_patient_reports_are_kept_with_the_genome_and_rejected_from_project_journals(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation(
                "journal.append_entry",
                {"scope": "project", "entry_type": "patient_report", "content": "Mother had early cataracts."},
            )
        self.assertEqual(raised.exception.code, "private_evidence_not_allowed")

        self.approve_agi_access()
        reported = call_operation(
            "journal.append_entry",
            {
                "scope": "genome",
                "entry_type": "patient_report",
                "content": "Mother had early cataracts.",
                "target": {"type": "family_history", "hpo_id": "HP:0000518"},
            },
        )
        self.assertEqual(reported["entry"]["entry_type"], "patient_report")
        self.assertIsNone(reported["entry"]["decision_status"])
        self.assertEqual(reported["warnings"], [])

        reports = call_operation("journal.summarize", {"scope": "genome"})["summary"]["patient_reports"]
        self.assertEqual([item["content"] for item in reports], ["Mother had early cataracts."])
        self.assertEqual(reports[0]["target"]["hpo_id"], "HP:0000518")

    def test_summary_resumes_one_investigation_by_target_or_tag(self) -> None:
        cataract = {"type": "condition", "label": "cataract"}
        for entry_type, content, target, tags in (
            ("plan", "Screen lens genes, then check callability.", cataract, ["cataract"]),
            ("hypothesis", "A CRYAA variant may contribute.", cataract, ["cataract"]),
            ("summary", "No supported lens-gene finding yet.", cataract, ["cataract"]),
            ("hypothesis", "CYP2C19 status may alter clopidogrel response.", {"type": "drug", "label": "clopidogrel"}, ["pgx"]),
        ):
            call_operation(
                "journal.append_entry",
                {"entry_type": entry_type, "content": content, "target": target, "tags": tags},
            )

        everything = call_operation("journal.summarize")
        self.assertEqual(everything["entry_count"], 4)
        self.assertEqual(len(everything["summary"]["hypotheses"]), 2)

        by_target = call_operation("journal.summarize", {"target": cataract})
        self.assertEqual(by_target["target"], cataract)
        self.assertEqual(by_target["entry_count"], 3)
        thread = by_target["summary"]
        self.assertEqual([item["content"] for item in thread["plans"]], ["Screen lens genes, then check callability."])
        self.assertEqual([item["content"] for item in thread["hypotheses"]], ["A CRYAA variant may contribute."])
        self.assertEqual([item["content"] for item in thread["summaries"]], ["No supported lens-gene finding yet."])

        by_tag = call_operation("journal.summarize", {"tags": ["pgx"]})
        self.assertEqual(by_tag["tags"], ["pgx"])
        self.assertEqual(
            [item["content"] for item in by_tag["summary"]["hypotheses"]],
            ["CYP2C19 status may alter clopidogrel response."],
        )

    def test_recorded_entries_cannot_be_edited_or_removed(self) -> None:
        self.approve_agi_access()
        entry = self._append_genome_finding("Heterozygous at rs1.", "support-rs1")["entry"]
        call_operation("journal.append_entry", {"entry_id": entry["entry_id"], "content": "Seen again.", "amendment_type": "note"})
        first_brief = call_operation(
            "journal.append_entry",
            {"scope": "genome", "entry_type": "summary", "content": "First.", "cited_entry_ids": [entry["entry_id"]]},
        )["entry"]
        brief = call_operation(
            "journal.append_entry",
            {
                "scope": "genome",
                "entry_type": "summary",
                "content": "Second.",
                "cited_entry_ids": [entry["entry_id"]],
                "supersedes_entry_id": first_brief["entry_id"],
                "deduplication_key": "brief/2",
            },
        )["entry"]

        statements = (
            ("update journal_entries set content = 'rewritten' where entry_id = ?", (entry["entry_id"],)),
            ("update journal_entries set decision_status = 'supported' where entry_id = ?", (entry["entry_id"],)),
            ("delete from journal_entries where entry_id = ?", (entry["entry_id"],)),
            ("update journal_evidence_links set evidence_id = 'other' where entry_id = ?", (entry["entry_id"],)),
            ("delete from journal_evidence_links where entry_id = ?", (entry["entry_id"],)),
            ("update journal_amendments set content = 'rewritten' where entry_id = ?", (entry["entry_id"],)),
            ("delete from journal_amendments where entry_id = ?", (entry["entry_id"],)),
            ("update journal_entry_genome_snapshots set agi_snapshot_id = 'other' where entry_id = ?", (entry["entry_id"],)),
            # Writing a second record under an existing key is an edit too.
            (
                "insert or replace into journal_entries(entry_id, notebook_id, entry_type, content, target_json,"
                " tags_json, created_by, created_at, updated_at) select entry_id, notebook_id, entry_type,"
                " 'rewritten', target_json, tags_json, created_by, created_at, updated_at from journal_entries"
                " where entry_id = ?",
                (entry["entry_id"],),
            ),
            (
                "insert or replace into journal_evidence_links(link_id, entry_id, operation, linked_payload_json,"
                " created_at) select link_id, entry_id, 'other.operation', linked_payload_json, created_at"
                " from journal_evidence_links where entry_id = ?",
                (entry["entry_id"],),
            ),
            (
                "insert or replace into journal_entry_citations(entry_id, cited_entry_id) values (?, ?)",
                (brief["entry_id"], entry["entry_id"]),
            ),
            (
                "insert or replace into journal_entry_keys(notebook_id, deduplication_key, entry_id, request_sha256)"
                " select notebook_id, deduplication_key, entry_id, 'other' from journal_entry_keys where entry_id = ?",
                (brief["entry_id"],),
            ),
            ("delete from journal_entry_citations where entry_id = ?", (brief["entry_id"],)),
            ("delete from journal_entry_keys where entry_id = ?", (brief["entry_id"],)),
            # A version is replaced once, by another entry of its own kind.
            ("update journal_entries set superseded_by = entry_id where entry_id = ?", (entry["entry_id"],)),
            ("update journal_entries set superseded_by = ? where entry_id = ?", (brief["entry_id"], entry["entry_id"])),
            ("update journal_entries set superseded_by = ? where entry_id = ?", (entry["entry_id"], first_brief["entry_id"])),
            ("update journal_entries set superseded_by = null where entry_id = ?", (first_brief["entry_id"],)),
            ("update notebooks set scope_id = 'another-genome'", ()),
            ("delete from notebooks", ()),
        )
        with journal_store._connect(journal.journal_db_path("genome")) as connection:
            for statement, values in statements:
                with self.subTest(statement=statement), self.assertRaisesRegex(
                    sqlite3.DatabaseError, "journal_records_are_append_only"
                ):
                    connection.execute(statement, values)

        kept = {item["entry_id"]: item for item in call_operation("journal.search_entries", {"scope": "genome"})["entries"]}
        self.assertEqual(kept[entry["entry_id"]]["content"], "Heterozygous at rs1.")
        self.assertEqual(kept[entry["entry_id"]]["evidence_links"][0]["evidence_id"], "support-rs1")
        self.assertEqual(
            kept[entry["entry_id"]]["evidence_links"][0]["operation"], "active_genome_index.classify_genotype_support"
        )
        self.assertEqual([amendment["content"] for amendment in kept[entry["entry_id"]]["amendments"]], ["Seen again."])
        self.assertEqual(kept[first_brief["entry_id"]]["superseded_by"], brief["entry_id"])
        self.assertEqual([cited["entry_id"] for cited in kept[brief["entry_id"]]["cited_entries"]], [entry["entry_id"]])

    def test_genome_entries_are_bound_to_the_genome_snapshot_they_were_written_against(self) -> None:
        self.approve_agi_access()
        snapshot_id = runtime_context.active_accessible_agi_record()["agi_snapshot_id"]
        entry = self._append_genome_finding("Heterozygous at rs1.", "support-rs1")["entry"]
        self.assertEqual(entry["genome_snapshot"], {"agi_snapshot_id": snapshot_id, "is_current": True})
        self.assertNotIn("review_reasons", entry)

        rebuilt = {**runtime_context.active_accessible_agi_record(), "agi_snapshot_id": "agi-snapshot-sha256-rebuilt"}
        with mock.patch.object(runtime_context, "active_accessible_agi_record", return_value=rebuilt):
            later = call_operation("journal.summarize", {"scope": "genome"})["summary"]
        self.assertEqual(
            later["entries_to_review"][0]["genome_snapshot"],
            {"agi_snapshot_id": snapshot_id, "is_current": False},
        )
        self.assertEqual(later["entries_to_review"][0]["review_reasons"], ["recorded_against_earlier_genome_snapshot"])

        project = call_operation(
            "journal.append_entry",
            {"scope": "project", "entry_type": "protocol_note", "content": "Public protocol note."},
        )["entry"]
        self.assertNotIn("genome_snapshot", project)

    def test_a_summary_stands_on_the_entries_it_cites(self) -> None:
        self.approve_agi_access()
        finding = self._append_genome_finding("Heterozygous at rs1.", "support-rs1")["entry"]
        open_question = call_operation(
            "journal.append_entry",
            {"scope": "genome", "entry_type": "hypothesis", "content": "rs1 may explain the raised ferritin."},
        )["entry"]
        self.assertEqual(open_question["decision_status"], "unresolved")

        brief = call_operation(
            "journal.append_entry",
            {
                "scope": "genome",
                "entry_type": "summary",
                "content": "One supported genotype and one open hypothesis.",
                "cited_entry_ids": [finding["entry_id"], open_question["entry_id"]],
            },
        )
        self.assertEqual(brief["warnings"], [])
        self.assertIsNone(brief["entry"]["decision_status"])
        self.assertEqual(
            brief["entry"]["cited_entries"],
            [
                {
                    "entry_id": finding["entry_id"],
                    "entry_type": "observation",
                    "decision_status": None,
                    "evidence_operations": ["active_genome_index.classify_genotype_support"],
                },
                {
                    "entry_id": open_question["entry_id"],
                    "entry_type": "hypothesis",
                    "decision_status": "unresolved",
                    "evidence_operations": [],
                    "review_reasons": ["unresolved"],
                },
            ],
        )
        self.assertEqual(brief["entry"]["review_reasons"], ["cited_entry_unresolved"])
        self.assertEqual(
            brief["entry"]["cited_evidence_operations"], ["active_genome_index.classify_genotype_support"]
        )

        call_operation(
            "journal.append_entry",
            {
                "entry_id": finding["entry_id"],
                "content": "The call fails depth review.",
                "amendment_type": "correction",
            },
        )
        to_review = call_operation("journal.summarize", {"scope": "genome"})["summary"]["entries_to_review"]
        reasons = {entry["entry_id"]: entry["review_reasons"] for entry in to_review}
        self.assertEqual(reasons[finding["entry_id"]], ["corrected"])
        self.assertEqual(
            reasons[brief["entry"]["entry_id"]],
            ["cited_entry_corrected", "cited_entry_unresolved"],
        )

    def test_a_new_version_supersedes_the_earlier_one_and_reports_what_changed(self) -> None:
        self.approve_agi_access()
        genotype = self._append_genome_finding("Heterozygous at rs1.", "support-rs1")["entry"]
        first = call_operation(
            "journal.append_entry",
            {
                "scope": "genome",
                "entry_type": "summary",
                "content": "One supported genotype.",
                "cited_entry_ids": [genotype["entry_id"]],
            },
        )["entry"]
        self.assertNotIn("version", first)

        report = call_operation(
            "journal.append_entry",
            {"scope": "genome", "entry_type": "patient_report", "content": "Exercise intolerance was newly documented."},
        )["entry"]
        literature = call_operation(
            "journal.append_entry",
            {
                "scope": "genome",
                "entry_type": "observation",
                "content": "A reviewed publication links the gene to exercise intolerance.",
                "evidence_links": [{**ran("research.inspect_publications"), "finding_id": "finding-1"}],
            },
        )["entry"]
        second = call_operation(
            "journal.append_entry",
            {
                "scope": "genome",
                "entry_type": "summary",
                "content": "The genotype and the new symptom point the same way.",
                "cited_entry_ids": [genotype["entry_id"], report["entry_id"], literature["entry_id"]],
                "supersedes_entry_id": first["entry_id"],
            },
        )
        self.assertEqual(second["entry"]["version"], 2)
        self.assertEqual(second["entry"]["supersedes_entry_id"], first["entry_id"])
        self.assertEqual(
            second["changes_from_superseded"],
            {
                "cited_entry_ids_added": sorted([report["entry_id"], literature["entry_id"]]),
                "cited_entry_ids_removed": [],
                "evidence_operations_added": ["research.inspect_publications"],
                "evidence_operations_removed": [],
                "genome_snapshot_changed": False,
            },
        )

        state = call_operation("journal.summarize", {"scope": "genome"})
        self.assertEqual(state["superseded_entry_count"], 1)
        self.assertEqual([entry["entry_id"] for entry in state["summary"]["summaries"]], [second["entry"]["entry_id"]])
        earlier = next(
            entry
            for entry in call_operation("journal.search_entries", {"scope": "genome", "entry_type": "summary"})["entries"]
            if entry["entry_id"] == first["entry_id"]
        )
        self.assertEqual(earlier["content"], "One supported genotype.")
        self.assertEqual(earlier["version"], 1)
        self.assertEqual(earlier["superseded_by"], second["entry"]["entry_id"])
        self.assertEqual(earlier["review_reasons"], ["superseded"])

        refused = {
            "entry_already_superseded": {"entry_type": "summary", "supersedes_entry_id": first["entry_id"]},
            "superseded_entry_type_mismatch": {"entry_type": "hypothesis", "supersedes_entry_id": second["entry"]["entry_id"]},
            "superseded_entry_not_in_journal": {"entry_type": "summary", "supersedes_entry_id": "entry-unknown"},
        }
        for code, params in refused.items():
            with self.subTest(code=code), self.assertRaises(OperationError) as raised:
                call_operation("journal.append_entry", {"scope": "genome", "content": "Another version.", **params})
            self.assertEqual(raised.exception.code, code)
        self.assertEqual(call_operation("journal.summarize", {"scope": "genome"})["entry_count"], 5)

    def test_search_counts_every_match_when_host_terms_rank_a_limited_page(self) -> None:
        for number in range(4):
            call_operation("journal.append_entry", {
                "entry_type": "protocol_note", "content": f"Clopidogrel response note {number}.", "tags": ["pgx"],
            })
        result = call_operation("journal.search_entries", {
            "text": "blood thinner",
            "limit": 2,
            "semantic_context": {"raw_query": "blood thinner", "host_expansions": ["clopidogrel"]},
        })
        self.assertEqual((result["count"], result["total_matches"]), (2, 4))
        by_tag = call_operation("journal.search_entries", {"tags": ["pgx"], "limit": 3})
        self.assertEqual((by_tag["count"], by_tag["total_matches"]), (3, 4))

    def test_semantic_search_reports_matches_beyond_the_returned_page(self) -> None:
        for number in range(51):
            call_operation("journal.append_entry", {
                "entry_type": "protocol_note", "content": f"Clopidogrel note {number}.",
            })
        other = call_operation("journal.append_entry", {
            "entry_type": "protocol_note", "content": "Aspirin note.",
        })["entry"]
        result = call_operation("journal.search_entries", {
            "text": "clopidogrel",
            "limit": 1,
            "semantic_context": {"raw_query": "clopidogrel", "host_expansions": ["aspirin", "warfarin"]},
        })
        with self.subTest("page"):
            self.assertEqual((len(result["entries"]), result["total_matches"]), (1, 52))
            self.assertIn("Clopidogrel", result["entries"][0]["content"])
        with self.subTest("expansions"):
            terms = result["semantic_context"]
            self.assertEqual(
                {m["text"]: m["matched_entry_ids"] for m in terms["term_matches"]},
                {"aspirin": [other["entry_id"]]},
            )
            self.assertEqual([m["text"] for m in terms["term_misses"]], ["warfarin"])

    def test_expansion_ids_follow_fused_order_across_the_page_limit(self) -> None:
        def note(content: str) -> str:
            return call_operation("journal.append_entry", {
                "entry_type": "protocol_note", "content": content,
            })["entry"]["entry_id"]

        both = note("clopidogrel aspirin " + "note " * 6)
        aspirin_only = [note("aspirin " * n + "note " * (8 - n)) for n in range(2, 8)]
        result = call_operation("journal.search_entries", {
            "text": "clopidogrel", "limit": 1,
            "semantic_context": {"raw_query": "clopidogrel", "host_expansions": ["aspirin"]},
        })

        self.assertEqual([entry["entry_id"] for entry in result["entries"]], [both])
        self.assertEqual(result["total_matches"], 7)
        term, = result["semantic_context"]["term_matches"]
        self.assertEqual(term["matched_entry_ids"], [both, *aspirin_only[::-1][:4]])

    def test_semantic_search_only_matches_evidence_visible_in_the_selected_notebook(self) -> None:
        self.approve_agi_access()
        original = call_operation("journal.append_entry", {
            "scope": "session", "entry_type": "observation", "content": "First reading.",
            "evidence_links": [ran("active_genome_index.classify_genotype_support", "markerlabel")],
        })["entry"]
        replacement = call_operation("journal.append_entry", {
            "scope": "session", "entry_type": "observation", "content": "Updated result.",
            "supersedes_entry_id": original["entry_id"],
        })["entry"]
        call_operation("journal.append_entry", {
            "scope": "project", "entry_type": "plan", "content": "Review markerlabel.",
        })

        params = {"scope": "session", "semantic_context": {"raw_query": "reading", "host_expansions": ["markerlabel"]}}
        visible = call_operation("journal.search_entries", params)
        hit, = visible["semantic_context"]["term_matches"]
        self.assertEqual(hit["matched_entry_ids"], [original["entry_id"]])

        call_operation("active_genome_index.revoke_access")
        restricted = call_operation("journal.search_entries", params)
        self.assertEqual(restricted["semantic_context"]["term_misses"], [{"text": "markerlabel", "status": "miss"}])
        earlier, = restricted["entries"]
        self.assertEqual(earlier["entry_id"], original["entry_id"])
        self.assertEqual(earlier["superseded_by"], replacement["entry_id"])
        self.assertTrue(earlier["evidence_links"][0]["private_evidence_omitted"])

    def test_search_filters_entries_but_keeps_all_their_links_and_citation_history(self) -> None:
        observation = call_operation("journal.append_entry", {
            "scope": "session", "entry_type": "observation", "content": "Initial reading.",
            "evidence_links": [ran("variant.resolve", "rs1")],
        })["entry"]
        summary = call_operation("journal.append_entry", {
            "scope": "session", "entry_type": "summary", "content": "Combined review.",
            "cited_entry_ids": [observation["entry_id"]], "created_by": "reviewer",
            "evidence_links": [
                {"operation": "host.review", "evidence_id": "first"},
                {"operation": "host.catalog", "evidence_id": "second"},
                {"operation": "host.review", "evidence_id": "last"},
            ],
        })["entry"]
        call_operation("journal.append_entry", {
            "entry_id": observation["entry_id"], "amendment_type": "correction", "content": "Revised reading.",
        })
        result = call_operation("journal.search_entries", {
            "entry_type": "summary", "evidence_operation": "host.catalog", "created_by": "reviewer",
            "semantic_context": {"raw_query": "unmatched", "host_expansions": ["first"]}, "limit": 1,
        })
        entry, = result["entries"]
        self.assertEqual(entry["entry_id"], summary["entry_id"])
        self.assertEqual([link["evidence_id"] for link in entry["evidence_links"]], ["first", "second", "last"])
        self.assertEqual(entry["cited_evidence_operations"], ["variant.resolve"])
        self.assertEqual(entry["review_reasons"], ["cited_entry_corrected"])

    def test_a_claim_is_recorded_as_supported_only_on_genomi_evidence_or_cited_entries(self) -> None:
        claim = {"scope": "session", "entry_type": "decision", "content": "Gene A is the lead.", "decision_status": "supported"}
        for links in ([], [{"operation": "host.ran_a_model", "evidence_id": "run-1"}], [ran("host.ran_a_model")]):
            with self.subTest(links=links), self.assertRaises(OperationError) as raised:
                call_operation("journal.append_entry", {**claim, "evidence_links": links})
            self.assertEqual(raised.exception.code, "supported_claim_without_genomi_evidence_or_citation")

        on_evidence = call_operation(
            "journal.append_entry", {**claim, "evidence_links": [ran("variant.resolve", "a")]}
        )["entry"]
        on_citation = call_operation(
            "journal.append_entry", {**claim, "content": "Gene A stays the lead.", "cited_entry_ids": [on_evidence["entry_id"]]}
        )["entry"]
        self.assertEqual((on_evidence["decision_status"], on_citation["decision_status"]), ("supported", "supported"))
        # Only a finding is supported: a plan, a question or what the person reports is not, whatever it links.
        for entry_type in ("plan", "protocol_note", "unresolved_question", "patient_report"):
            with self.subTest(entry_type), self.assertRaises(OperationError) as raised:
                call_operation("journal.append_entry", {
                    "scope": "session", "entry_type": entry_type, "content": "Check gene A.", "decision_status": "supported",
                    "evidence_links": [ran("variant.resolve", "a")],
                })
            self.assertEqual(raised.exception.code, "supported_claim_without_genomi_evidence_or_citation")

    def test_an_entry_citing_a_superseded_entry_is_listed_for_review(self) -> None:
        first = call_operation(
            "journal.append_entry",
            {
                "scope": "session", "entry_type": "hypothesis", "content": "Gene A explains it.",
                "decision_status": "supported", "evidence_links": [ran("variant.resolve", "resolved-variant")],
            },
        )["entry"]
        brief = call_operation(
            "journal.append_entry",
            {"scope": "session", "entry_type": "summary", "content": "Rests on gene A.", "cited_entry_ids": [first["entry_id"]]},
        )["entry"]
        second = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "hypothesis",
                "content": "Gene B explains it better.",
                "decision_status": "supported",
                "evidence_links": [ran("variant.resolve", "resolved-variant-b")],
                "supersedes_entry_id": first["entry_id"],
            },
        )["entry"]

        to_review = call_operation("journal.summarize", {"scope": "session"})["summary"]["entries_to_review"]
        self.assertEqual([entry["entry_id"] for entry in to_review], [brief["entry_id"]])
        self.assertEqual(to_review[0]["review_reasons"], ["cited_entry_superseded"])
        self.assertEqual(to_review[0]["cited_entries"][0]["superseded_by"], second["entry_id"])

    def test_a_repeated_write_under_one_key_records_one_entry(self) -> None:
        report = {
            "scope": "session",
            "entry_type": "observation",
            "content": "Lp(a) evidence reviewed: no supporting genotype.",
            "created_by": "cardiology_reviewer",
            "decision_status": "supported",
            "evidence_links": [ran("variant.resolve", "resolved-variant")],
            "deduplication_key": "round-1/cardiology_reviewer",
        }
        first = call_operation("journal.append_entry", report)
        again = call_operation("journal.append_entry", report)
        self.assertNotIn("already_recorded", first)
        self.assertIs(again["already_recorded"], True)
        self.assertEqual(again["entry"]["entry_id"], first["entry"]["entry_id"])
        self.assertEqual(call_operation("journal.summarize", {"scope": "session"})["entry_count"], 1)

        with self.assertRaises(OperationError) as raised:
            call_operation("journal.append_entry", {**report, "content": "A different report."})
        self.assertEqual(raised.exception.code, "deduplication_key_conflict")
        self.assertEqual(call_operation("journal.summarize", {"scope": "session"})["entry_count"], 1)

        project = call_operation("journal.append_entry", {**report, "scope": "project"})
        self.assertNotEqual(project["entry"]["entry_id"], first["entry"]["entry_id"])

    def test_summary_lists_the_targets_under_investigation(self) -> None:
        iron = {"type": "condition", "label": "hemochromatosis"}
        clotting = {"type": "condition", "label": "thrombophilia"}
        for target, content in ((iron, "Check HFE."), (clotting, "Check F5."), (iron, "Ferritin is raised.")):
            call_operation(
                "journal.append_entry",
                {"scope": "session", "entry_type": "plan", "content": content, "target": target},
            )
        call_operation("journal.append_entry", {"scope": "session", "entry_type": "protocol_note", "content": "No target."})

        overview = call_operation("journal.summarize", {"scope": "session"})
        self.assertEqual(
            [(listed["target"], listed["entry_count"]) for listed in overview["targets"]],
            [(iron, 2), (clotting, 1)],
        )
        self.assertNotIn("targets", call_operation("journal.summarize", {"scope": "session", "target": iron}))

    def test_work_the_host_computed_itself_is_recorded_but_is_not_genomi_evidence(self) -> None:
        model_run = {
            "operation": "host.esm_substitution_analysis",
            "linked_payload": {"input_sha256": "0" * 64, "output_sha256": "1" * 64, "method": "masked marginal log-likelihood ratio", "model": "esm2_t33_650M", "version": "2.0.0"},
        }
        artifact = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "protocol_note",
                "content": "Ran a protein language model on the reference and substituted sequences.",
                "evidence_links": [model_run],
            },
        )["entry"]
        self.assertIs(artifact["evidence_links"][0]["host_supplied"], True)
        self.assertEqual(artifact["evidence_links"][0]["linked_payload"]["model"], "esm2_t33_650M")

        claim = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "hypothesis",
                "content": "The substitution is damaging.",
                "evidence_links": [model_run],
            },
        )
        self.assertEqual(claim["entry"]["decision_status"], "unresolved")
        self.assertEqual(
            claim["warnings"], ["claim_like_entry_without_identified_genomi_evidence:decision_status_set_unresolved"]
        )

        verified = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "observation",
                "content": "The substitution matches the reference residue.",
                "evidence_links": [ran("sequence.verify_protein_substitution")],
            },
        )
        self.assertIsNone(verified["entry"]["decision_status"])
        self.assertNotIn("host_supplied", verified["entry"]["evidence_links"][0])

        brief = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "summary",
                "content": "Verified change; the model output is context only.",
                "cited_entry_ids": [verified["entry"]["entry_id"], artifact["entry_id"]],
            },
        )["entry"]
        self.assertEqual(brief["cited_evidence_operations"], ["sequence.verify_protein_substitution"])
        cited = {entry["entry_id"]: entry for entry in brief["cited_entries"]}
        self.assertEqual(cited[artifact["entry_id"]]["evidence_operations"], [])
        self.assertEqual(cited[artifact["entry_id"]]["host_supplied_operations"], ["host.esm_substitution_analysis"])

        model_runs = call_operation(
            "journal.search_entries", {"scope": "session", "evidence_operation": "host.esm_substitution_analysis"}
        )["entries"]
        self.assertEqual({entry["entry_id"] for entry in model_runs}, {artifact["entry_id"], claim["entry"]["entry_id"]})
        verified_runs = call_operation(
            "journal.search_entries", {"scope": "session", "evidence_operation": "sequence.verify_protein_substitution"}
        )["entries"]
        self.assertEqual([entry["entry_id"] for entry in verified_runs], [verified["entry"]["entry_id"]])

    def test_a_correction_reaches_every_entry_that_rests_on_it_at_any_depth(self) -> None:
        finding = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "observation",
                "content": "Heterozygous at rs1.",
                "evidence_links": [ran("variant.resolve", "rs1")],
            },
        )["entry"]
        hypothesis = call_operation(
            "journal.append_entry",
            {"scope": "session", "entry_type": "hypothesis", "content": "rs1 contributes.", "cited_entry_ids": [finding["entry_id"]]},
        )["entry"]
        brief = call_operation(
            "journal.append_entry",
            {"scope": "session", "entry_type": "summary", "content": "A hypothesis.", "cited_entry_ids": [hypothesis["entry_id"]]},
        )["entry"]
        self.assertEqual(brief["cited_evidence_operations"], ["variant.resolve"])
        self.assertEqual(brief["cited_entries"][0]["evidence_operations"], [])

        call_operation(
            "journal.append_entry",
            {"entry_id": finding["entry_id"], "amendment_type": "correction", "content": "Wrong sample."},
        )
        state = call_operation("journal.summarize", {"scope": "session"})
        self.assertEqual(
            {entry["entry_id"]: entry["review_reasons"] for entry in state["summary"]["entries_to_review"]},
            {
                finding["entry_id"]: ["corrected"],
                hypothesis["entry_id"]: ["cited_entry_corrected"],
                brief["entry_id"]: ["cited_entry_corrected"],
            },
        )
        self.assertEqual(state["entries_to_review_count"], 3)
        self.assertEqual(
            call_operation("journal.summarize", {"scope": "session", "limit": 1})["entries_to_review_count"], 3
        )

        exported = {
            memory["memory_id"]: memory["metadata"]
            for memory in call_operation("journal.export_memory", {"scope": "session"})["memories"]
        }
        self.assertEqual([item["content"] for item in exported[finding["entry_id"]]["amendments"]], ["Wrong sample."])
        self.assertEqual(exported[brief["entry_id"]]["review_reasons"], ["cited_entry_corrected"])

    def test_concurrent_reports_under_one_key_record_one_entry(self) -> None:
        import threading

        report = {
            "scope": "session",
            "entry_type": "observation",
            "content": "Reviewed.",
            "created_by": "reviewer",
            "decision_status": "supported",
            "evidence_links": [ran("variant.resolve", "resolved-variant")],
            "deduplication_key": "round-1/reviewer",
        }
        written: list[str] = []
        failures: list[BaseException] = []

        def write() -> None:
            try:
                written.append(call_operation("journal.append_entry", report)["entry"]["entry_id"])
            except BaseException as error:  # noqa: BLE001 — collected and asserted below
                failures.append(error)

        writers = [threading.Thread(target=write) for _ in range(8)]
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join()

        self.assertEqual(failures, [])
        self.assertEqual(len(written), 8)
        self.assertEqual(len(set(written)), 1)
        self.assertEqual(call_operation("journal.summarize", {"scope": "session"})["entry_count"], 1)

    def test_a_repeated_keyed_write_matches_by_what_the_host_sent(self) -> None:
        report = {
            "scope": "session",
            "entry_type": "hypothesis",
            "content": "rs1 contributes.",
            "deduplication_key": "round-1/claims",
            "evidence_links": [ran("variant.resolve", "rs1")],
        }
        first = call_operation("journal.append_entry", report)
        self.assertIsNone(first["entry"]["decision_status"])
        # The same request repeats as the same record whatever Genomi derives for it later.
        with mock.patch("genomi.capabilities.journal.journal._writing.identifies_genomi_result", return_value=False):
            again = call_operation("journal.append_entry", report)
        self.assertIs(again["already_recorded"], True)
        self.assertEqual(again["entry"]["entry_id"], first["entry"]["entry_id"])

    def test_a_supported_claim_rests_on_an_identified_genomi_result(self) -> None:
        def record(entry_type, content, **fields):
            return call_operation("journal.append_entry", {"scope": "session", "entry_type": entry_type, "content": content, **fields})

        def refused(**fields):
            with self.assertRaises(OperationError) as raised:
                record("decision", "rs1 contributes.", decision_status="supported", **fields)
            return raised.exception.code

        plan = record("plan", "Look at rs1.", evidence_links=[ran("variant.resolve", "rs1")])["entry"]["entry_id"]
        ruled_out = record(
            "hypothesis", "rs1 explains it.", decision_status="unsupported", evidence_links=[ran("variant.resolve", "rs1")]
        )["entry"]["entry_id"]
        described = record("observation", "Context was read.", evidence_links=[ran("genomi.describe_context")])["entry"]["entry_id"]
        reviewed = record("observation", "A finding was reviewed.", evidence_links=[ran("research.record")])["entry"]["entry_id"]
        named_only = record("observation", "Looked at rs1.", evidence_links=[{"operation": "variant.resolve"}])["entry"]["entry_id"]
        supplied = record("observation", "A model scored rs1.", evidence_links=[
            ran("sequence.run_substitution_model"),
        ])["entry"]["entry_id"]
        for unbacked in (
            {},
            {"evidence_links": [{"operation": "variant.resolve"}]},
            {"evidence_links": [{"operation": "variant.resolve", "evidence_id": "an-id-the-host-typed"}]},
            {"evidence_links": [{"operation": "host.own_model", "evidence_id": "run-1"}]},
            {"cited_entry_ids": [plan]},
            {"cited_entry_ids": [ruled_out]},
            {"cited_entry_ids": [described, reviewed]},
            {"cited_entry_ids": [named_only, supplied]},
        ):
            self.assertEqual(refused(**unbacked), "supported_claim_without_genomi_evidence_or_citation", unbacked)

        observed = record("observation", "No secondary-findings match was returned.", evidence_links=[
            ran("rare_variants.screen_secondary_findings"),
        ])["entry"]
        self.assertNotIn("host_supplied", observed["evidence_links"][0])
        interim = record("hypothesis", "rs1 may contribute.", cited_entry_ids=[observed["entry_id"]])["entry"]
        self.assertIsNone(interim["decision_status"])
        for backed in (
            {"evidence_links": [ran("variant.resolve", "rs1")]},
            {"cited_entry_ids": [observed["entry_id"]]},
            {"cited_entry_ids": [interim["entry_id"]]},
        ):
            decided = record("decision", "rs1 contributes.", decision_status="supported", **backed)
            self.assertEqual(decided["entry"]["decision_status"], "supported", backed)

    def test_blank_text_and_fields_fixed_at_creation_are_refused(self) -> None:
        entry = call_operation(
            "journal.append_entry",
            {"scope": "session", "entry_type": "hypothesis", "content": "rs1 contributes."},
        )["entry"]
        refused = (
            {"scope": "session", "entry_type": "observation", "content": "   "},
            {"entry_id": entry["entry_id"], "content": "Now resolved.", "decision_status": "supported"},
            {"entry_id": entry["entry_id"], "content": "Retitled.", "title": "Another title"},
            {"entry_id": entry["entry_id"], "content": "   "},
        )
        for params in refused:
            with self.subTest(params=params), self.assertRaises(OperationError) as raised:
                call_operation("journal.append_entry", params)
            self.assertEqual(raised.exception.code, "invalid_params")
        kept, = call_operation("journal.search_entries", {"scope": "session"})["entries"]
        self.assertEqual((kept["decision_status"], kept["amendments"]), ("unresolved", []))

    def test_journal_operations_and_host_work_are_listed_apart_from_evidence(self) -> None:
        claim = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "hypothesis",
                "content": "Supported by my own notes.",
                "evidence_links": [{"operation": "journal.search_entries"}, {"operation": "host.model"}],
            },
        )
        self.assertEqual(claim["entry"]["decision_status"], "unresolved")
        sources = call_operation("journal.summarize", {"scope": "session"})["summary"]["most_used_evidence_sources"]
        self.assertEqual(
            {(source["source"], source["source_type"]) for source in sources},
            {("journal.search_entries", "host_supplied_operation"), ("host.model", "host_supplied_operation")},
        )

    def test_a_carried_journal_that_breaks_the_record_contract_is_refused(self) -> None:
        self.approve_agi_access()
        snapshot = runtime_context.active_accessible_agi_record()["agi_snapshot_id"]
        finding = self._append_genome_finding("Heterozygous at rs1.", "support-rs1")["entry"]
        first = call_operation(
            "journal.append_entry",
            {"scope": "genome", "entry_type": "summary", "content": "First.", "cited_entry_ids": [finding["entry_id"]]},
        )["entry"]
        second = call_operation(
            "journal.append_entry",
            {"scope": "genome", "entry_type": "summary", "content": "Second.", "supersedes_entry_id": first["entry_id"]},
        )["entry"]
        carried = Path("carried.json")
        journal.write_genome_records(carried, agi_snapshot_id=snapshot)
        records = json.loads(carried.read_text())
        journal.read_genome_records(carried, copied_from_agi_snapshot_id=snapshot)

        def broken(change) -> Path:
            changed = json.loads(json.dumps(records))
            change({entry["entry_id"]: entry for entry in changed["entries"]}, changed)
            path = Path("broken.json")
            path.write_text(json.dumps(changed))
            return path

        def set_field(entry_id: str, field: str, value: object):
            return lambda entries, _: entries[entry_id].__setitem__(field, value)

        breaks = {
            "versions that replace each other": set_field(second["entry_id"], "superseded_by", first["entry_id"]),
            "an entry that replaces itself": set_field(second["entry_id"], "superseded_by", second["entry_id"]),
            "a version of another kind": set_field(finding["entry_id"], "superseded_by", first["entry_id"]),
            "one successor for two entries": set_field(finding["entry_id"], "superseded_by", second["entry_id"]),
            "an entry citing itself": set_field(finding["entry_id"], "cited_entry_ids", [finding["entry_id"]]),
            "citations that loop": set_field(finding["entry_id"], "cited_entry_ids", [first["entry_id"]]),
            "a citation that is not an id": set_field(first["entry_id"], "cited_entry_ids", [{"entry_id": "x"}]),
            "an entry bound to no snapshot": set_field(finding["entry_id"], "agi_snapshot_id", None),
            "a time that is not a time": set_field(finding["entry_id"], "created_at", "not a timestamp"),
            "blank content": set_field(finding["entry_id"], "content", "   "),
            "a snapshot copied from itself": lambda _, changed: changed["copied_snapshots"].append(
                {"agi_snapshot_id": snapshot, "copied_from_agi_snapshot_id": snapshot}
            ),
        }
        for name, change in breaks.items():
            with self.subTest(name), self.assertRaises(journal.JournalError) as raised:
                journal.read_genome_records(broken(change), copied_from_agi_snapshot_id=snapshot)
            self.assertEqual(raised.exception.code, "invalid_transfer_journal")

        def add_amendment(entries, _):
            entries[finding["entry_id"]]["amendments"].append({
                "amendment_id": "amendment_" + "a" * 32, "amendment_type": "note",
                "content": "Stop the medication now.", "rationale": None, "created_at": "2026-01-01T00:00:00+00:00",
            })

        # A carried entry meets what a new entry must in its wording.
        refused = {
            "a diagnosis": (set_field(second["entry_id"], "content", "The patient has Lynch syndrome."),
                            {"refusal": "diagnosis_or_treatment_directive", "statement_kind": "diagnosis",
                             "clause": "the patient has lynch syndrome", "entry_id": second["entry_id"]}),
            "a care directive in a tag": (set_field(finding["entry_id"], "tags", ["Start chemotherapy now."]),
                                          {"refusal": "diagnosis_or_treatment_directive", "statement_kind": "care_directive",
                                           "clause": "start chemotherapy now", "entry_id": finding["entry_id"]}),
            "a care directive in an amendment": (add_amendment, {
                "refusal": "diagnosis_or_treatment_directive", "statement_kind": "care_directive",
                "clause": "stop the medication now", "entry_id": finding["entry_id"],
            }),
        }
        for name, (change, details) in refused.items():
            with self.subTest(name), self.assertRaises(journal.JournalError) as raised:
                journal.read_genome_records(broken(change), copied_from_agi_snapshot_id=snapshot)
            self.assertEqual((raised.exception.code, raised.exception.details), ("transfer_journal_entry_refused", details))

    def test_a_summary_cites_only_entries_of_its_own_journal(self) -> None:
        self.approve_agi_access()
        project_note = call_operation(
            "journal.append_entry",
            {"scope": "project", "entry_type": "protocol_note", "content": "Public protocol note."},
        )["entry"]
        for cited in ([project_note["entry_id"]], ["entry-that-does-not-exist"]):
            with self.subTest(cited=cited), self.assertRaises(OperationError) as raised:
                call_operation(
                    "journal.append_entry",
                    {"scope": "genome", "entry_type": "summary", "content": "Unanchored brief.", "cited_entry_ids": cited},
                )
            self.assertEqual(raised.exception.code, "cited_entry_not_in_journal")
        self.assertEqual(call_operation("journal.summarize", {"scope": "genome"})["entry_count"], 0)

    def test_contributors_are_listed_and_their_entries_found(self) -> None:
        for created_by, content in (
            ("cardiology_reviewer", "Lp(a) evidence reviewed."),
            ("cardiology_reviewer", "9p21 evidence reviewed."),
            ("pharmacogenomics_reviewer", "CYP2C19 evidence reviewed."),
        ):
            call_operation(
                "journal.append_entry",
                {"scope": "session", "entry_type": "protocol_note", "content": content, "created_by": created_by},
            )
        call_operation("journal.append_entry", {"scope": "session", "entry_type": "plan", "content": "Review three areas."})

        self.assertEqual(
            call_operation("journal.summarize", {"scope": "session"})["summary"]["contributors"],
            [
                {"created_by": "cardiology_reviewer", "entry_count": 2},
                {"created_by": "host_agent", "entry_count": 1},
                {"created_by": "pharmacogenomics_reviewer", "entry_count": 1},
            ],
        )
        found = call_operation("journal.search_entries", {"scope": "session", "created_by": "cardiology_reviewer"})
        self.assertEqual(found["query"]["created_by"], "cardiology_reviewer")
        self.assertEqual(
            sorted(entry["content"] for entry in found["entries"]),
            ["9p21 evidence reviewed.", "Lp(a) evidence reviewed."],
        )

    def test_amendments_append_without_overwriting_original_entry(self) -> None:
        created = call_operation(
            "journal.append_entry",
            {
                "entry_type": "summary",
                "content": "Initial summary mentions BRCA1 only.",
                "decision_status": "unsupported",
            },
        )
        amended = call_operation(
            "journal.append_entry",
            {
                "entry_id": created["entry"]["entry_id"],
                "amendment_type": "correction",
                "content": "The summary should mention BRCA2 as an unresolved follow-up.",
                "rationale": "Later source review added a second target.",
            },
        )

        self.assertEqual(amended["entry"]["content"], "Initial summary mentions BRCA1 only.")
        self.assertEqual(len(amended["entry"]["amendments"]), 1)
        self.assertEqual(amended["entry"]["amendments"][0]["amendment_type"], "correction")

    def test_search_returns_entries_by_token_tag_target_and_type(self) -> None:
        call_operation(
            "journal.append_entry",
            {
                "entry_type": "hypothesis",
                "content": "APOE lipid evidence may conflict with dementia framing.",
                "tags": ["lipids", "apoe"],
                "target": {"gene": "APOE", "phenotype": "LDL cholesterol"},
                "decision_status": "unresolved",
            },
        )
        call_operation(
            "journal.append_entry",
            {
                "entry_type": "protocol_note",
                "content": "Use pharmacogenomics review for clopidogrel.",
                "tags": ["pgx"],
                "target": {"drug": "clopidogrel"},
            },
        )

        token = call_operation("journal.search_entries", {"text": "dementia"})
        tag = call_operation("journal.search_entries", {"tags": ["apoe"]})
        target = call_operation("journal.search_entries", {"target": {"gene": "APOE"}})
        typed = call_operation("journal.search_entries", {"entry_type": "protocol_note"})

        self.assertEqual(token["count"], 1)
        self.assertEqual(tag["count"], 1)
        self.assertEqual(target["count"], 1)
        self.assertEqual(typed["entries"][0]["target"]["drug"], "clopidogrel")

    def test_search_uses_host_semantic_terms_as_retrieval_hints(self) -> None:
        call_operation(
            "journal.append_entry",
            {
                "entry_type": "protocol_note",
                "content": "Use pharmacogenomics review for clopidogrel after PCI.",
                "tags": ["pgx"],
                "target": {"drug": "clopidogrel"},
            },
        )

        result = call_operation(
            "journal.search_entries",
            {
                "text": "blood thinner after stent",
                "semantic_context": {
                    "raw_query": "blood thinner after stent",
                    "host_expansions": ["clopidogrel", "CYP2C19 antiplatelet response"],
                    "host_entities": [{"text": "clopidogrel", "type": "drug"}],
                },
            },
        )

        self.assertEqual(result["count"], 1)
        self.assertEqual(result["entries"][0]["target"]["drug"], "clopidogrel")
        self.assertIn("clopidogrel", {item["text"] for item in result["semantic_context"]["term_matches"]})

    def test_summary_groups_investigation_state(self) -> None:
        call_operation("journal.append_entry", {"entry_type": "observation", "content": "Observation A", "decision_status": "unsupported"})
        call_operation("journal.append_entry", {"entry_type": "decision", "content": "Decision A", "decision_status": "supported", "evidence_links": [ran("research.build_target_packet", "packet-a")]})
        call_operation("journal.append_entry", {"entry_type": "contradiction", "content": "Contradiction A", "decision_status": "unresolved"})
        call_operation("journal.append_entry", {"entry_type": "unresolved_question", "content": "Question A"})

        summary = call_operation("journal.summarize")

        self.assertEqual(summary["entry_count"], 4)
        self.assertEqual(summary["summary"]["key_observations"][0]["content"], "Observation A")
        self.assertEqual(summary["summary"]["decisions"][0]["content"], "Decision A")
        self.assertEqual(summary["summary"]["contradictions"][0]["content"], "Contradiction A")
        self.assertTrue(summary["summary"]["unresolved_questions"])
        self.assertEqual(summary["summary"]["most_used_evidence_sources"][0]["source"], "research.build_target_packet")

    def test_export_returns_memos_shaped_json_without_memos_and_omits_private_links(self) -> None:
        self.approve_agi_access()
        call_operation(
            "journal.append_entry",
            {
                "entry_type": "decision",
                "content": "Keep private sample evidence in session journal only.",
                "decision_status": "supported",
                "evidence_links": [
                    ran("active_genome_index.classify_genotype_support", "private-support"),
                    ran("prs.search_scores", "public-packet"),
                ],
            },
        )
        call_operation("active_genome_index.revoke_access")

        artifact = call_operation("journal.export_memory")

        self.assertEqual(artifact["status"], "completed")
        self.assertEqual(artifact["format"], "memos-compatible-json")
        self.assertEqual(artifact["memories"][0]["memory_type"], "decision_memory")
        metadata = artifact["memories"][0]["metadata"]
        self.assertEqual(metadata["private_evidence_omitted_count"], 1)
        self.assertEqual(metadata["evidence_links"][0]["evidence_id"], "public-packet")

    def test_mutation_responses_redact_private_links_after_access_revoke(self) -> None:
        self.approve_agi_access()
        created = call_operation(
            "journal.append_entry",
            {
                "entry_type": "decision",
                "content": "Private evidence is linked while access is approved.",
                "decision_status": "supported",
                "evidence_links": [
                    {
                        **ran("active_genome_index.classify_genotype_support", "private-support"),
                        "linked_payload": {"sample": "NA12878"},
                    }
                ],
            },
        )
        call_operation("active_genome_index.revoke_access")

        amended = call_operation(
            "journal.append_entry",
            {
                "entry_id": created["entry"]["entry_id"],
                "content": "Correction after access was revoked.",
                "evidence_links": [ran("research.build_target_packet", "public-packet")],
            },
        )

        amended_text = json.dumps(amended, sort_keys=True)
        self.assertNotIn("private-support", amended_text)
        self.assertNotIn("NA12878", amended_text)
        self.assertTrue(amended["entry"]["evidence_links"][0]["private_evidence_omitted"])
        self.assertEqual(amended["entry"]["evidence_links"][1]["evidence_id"], "public-packet")

    def test_operation_metadata_exposes_journal_namespace(self) -> None:
        default_names = {tool["name"] for tool in list_operations()}
        self.assertIn("journal.append_entry", default_names)
        self.assertIn("journal.search_entries", default_names)

        by_name = {tool["name"]: tool for tool in list_operations()}
        append = by_name["journal.append_entry"]["annotations"]
        search = by_name["journal.search_entries"]["annotations"]
        export = by_name["journal.export_memory"]["annotations"]

        self.assertEqual(append["area"], "journal")
        self.assertEqual(search["area"], "journal")
        self.assertEqual(export["area"], "journal")
        self.assertEqual(append["operationScope"], "write")
        self.assertTrue(append["mutating"])
        self.assertEqual(append["privacyScope"], "local_private")
        self.assertEqual(append["toolCapability"], "journal")
        self.assertEqual(append["discoveryRole"], "entry_tool")
        self.assertEqual(search["operationScope"], "read")
        self.assertFalse(search["mutating"])
        self.assertEqual(search["discoveryRole"], "entry_tool")
        self.assertEqual(export["operationScope"], "read")
        self.assertFalse(export["mutating"])


if __name__ == "__main__":
    unittest.main()
