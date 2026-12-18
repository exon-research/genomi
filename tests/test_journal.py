from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from genomi.capabilities.journal import journal
from genomi.operations import OperationError, call_operation, list_operations
from genomi.operations.registry.errors import JsonObject
from genomi.runtime import context as runtime_context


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
        self.assertEqual(session["warnings"], ["claim_like_entry_without_evidence_links:decision_status_set_unresolved"])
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
                        "operation": "gwas.compare_variant_associations",
                        "evidence_id": "GCST-1",
                        "coverage_state": "covered",
                        "input_digest": "in-digest",
                        "output_digest": "out-digest",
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
                        "input_digest": "packet-in",
                        "output_digest": "packet-out",
                    }
                ],
            },
        )

        by_operation = {link["operation"]: link for link in linked["entry"]["evidence_links"]}
        self.assertEqual(by_operation["gwas.compare_variant_associations"]["evidence_id"], "GCST-1")
        self.assertEqual(by_operation["gwas.compare_variant_associations"]["coverage_state"], "covered")
        self.assertEqual(by_operation["gwas.compare_variant_associations"]["input_digest"], "in-digest")
        self.assertEqual(by_operation["gwas.compare_variant_associations"]["output_digest"], "out-digest")
        self.assertEqual(by_operation["research.build_target_packet"]["finding_id"], "finding-1")

    def test_project_journal_rejects_private_sample_evidence_links(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation(
                "journal.append_entry",
                {
                    "scope": "project",
                    "entry_type": "observation",
                    "content": "Sample callability was checked.",
                    "evidence_links": [
                        {
                            "operation": "active_genome_index.classify_genotype_support",
                            "evidence_id": "sample-support-1",
                        }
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
                "evidence_links": [{"operation": "active_genome_index.classify_genotype_support", "evidence_id": "support-1"}],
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
                "evidence_links": [
                    {"operation": "active_genome_index.classify_genotype_support", "evidence_id": evidence_id}
                ],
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

        statements = (
            ("update journal_entries set content = 'rewritten' where entry_id = ?", (entry["entry_id"],)),
            ("update journal_entries set decision_status = 'supported' where entry_id = ?", (entry["entry_id"],)),
            ("delete from journal_entries where entry_id = ?", (entry["entry_id"],)),
            ("update journal_evidence_links set evidence_id = 'other' where entry_id = ?", (entry["entry_id"],)),
            ("delete from journal_evidence_links where entry_id = ?", (entry["entry_id"],)),
            ("update journal_amendments set content = 'rewritten' where entry_id = ?", (entry["entry_id"],)),
            ("delete from journal_amendments where entry_id = ?", (entry["entry_id"],)),
            ("update journal_entry_genome_snapshots set agi_snapshot_id = 'other' where entry_id = ?", (entry["entry_id"],)),
        )
        with contextlib.closing(sqlite3.connect(journal.journal_db_path("genome"))) as connection:
            for statement, values in statements:
                with self.subTest(statement=statement), self.assertRaisesRegex(
                    sqlite3.DatabaseError, "journal_records_are_append_only"
                ):
                    connection.execute(statement, values)

        kept = call_operation("journal.search_entries", {"scope": "genome"})["entries"][0]
        self.assertEqual(kept["content"], "Heterozygous at rs1.")
        self.assertEqual(kept["evidence_links"][0]["evidence_id"], "support-rs1")
        self.assertEqual([amendment["content"] for amendment in kept["amendments"]], ["Seen again."])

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
                "evidence_links": [{"operation": "research.record", "finding_id": "finding-1"}],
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
                "evidence_operations_added": ["research.record"],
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

    def test_an_entry_citing_a_superseded_entry_is_listed_for_review(self) -> None:
        first = call_operation(
            "journal.append_entry",
            {"scope": "session", "entry_type": "hypothesis", "content": "Gene A explains it.", "decision_status": "supported"},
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
            "input_digest": "0" * 64,
            "output_digest": "1" * 64,
            "linked_payload": {"method": "masked marginal log-likelihood ratio", "model": "esm2_t33_650M", "version": "2.0.0"},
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
            claim["warnings"], ["claim_like_entry_with_only_host_supplied_links:decision_status_set_unresolved"]
        )

        verified = call_operation(
            "journal.append_entry",
            {
                "scope": "session",
                "entry_type": "observation",
                "content": "The substitution matches the reference residue.",
                "evidence_links": [{"operation": "sequence.verify_protein_substitution", "input_digest": "0" * 64}],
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
        tag = call_operation("journal.search_entries", {"tag": "apoe"})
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
                "query": "blood thinner after stent",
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
        call_operation("journal.append_entry", {"entry_type": "decision", "content": "Decision A", "decision_status": "supported", "evidence_links": [{"operation": "research.build_target_packet"}]})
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
                    {"operation": "active_genome_index.classify_genotype_support", "evidence_id": "private-support"},
                    {"operation": "research.build_target_packet", "evidence_id": "public-packet"},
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
                        "operation": "active_genome_index.classify_genotype_support",
                        "evidence_id": "private-support",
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
                "evidence_links": [{"operation": "research.build_target_packet", "evidence_id": "public-packet"}],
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
