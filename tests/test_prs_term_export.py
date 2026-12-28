"""A requested local score audit and the interactive sample must use the same review."""

import hashlib
import json
import os
import stat
from pathlib import Path
from unittest import mock

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.interfaces.presentation import present_result
from genomi.operations import OperationError, all_operations, call_operation
from genomi.runtime import context
from genomi.tables import GenomeTables
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


class ScoreExportTests(McpTrajectoryMixin, PolygenicScoreTestBase):
    def setUp(self):
        super().setUp()
        source = self._write_scoring_file()
        terms = ["1\t100\tC\tA\t-0.03", "1\t300\tG\tA\t-0.12", "1\t550\tA\tG\t0.4",
                 "1\t200\tT\tG\t0.15", "1\t100\tC\tA\t0.03", "1\t400\tA\tT\t0.2"]
        source.write_text("hm_chr\thm_pos\teffect_allele\tother_allele\teffect_weight\n" + "\n".join(terms * 7) + "\n")
        self.params = {"pgs_id": "PGS900001", "min_score_variants": 3}
        call_operation("prs.import_scoring_file", {"scoring_file": str(source), "pgs_id": self.params["pgs_id"]})
        self._select_approved_agi(self._write_indexed_vcf("example.vcf"))
        self.output = Path(self._home_tmp.name) / "review.json"

    def test_table_retains_score_criteria_and_all_selected_terms(self):
        with GenomeTables() as genome:
            table = genome.check_score_overlap(**self.params)
            self.assertEqual(len(table), 42)
            self.assertEqual(table.metadata["agi_snapshot_id"], genome.agi_snapshot_id)
            self.assertEqual(table.metadata["polygenic_score"]["pgs_id"], self.params["pgs_id"])
            self.assertTrue(table.metadata["criteria"])
            self.assertEqual(table.metadata["score_terms"]["total"], len(table))
            self.assertEqual(list(table)[:2], table.result["score_terms"]["rows"][:2])
            self.assertEqual(list(table), list(table))
            edited = next(iter(table))
            edited["effect_weight"] = 999
            edited.clear()
            self.assertEqual(next(iter(table)), table.result["score_terms"]["rows"][0])
            paused = iter(table)
            self.assertEqual(next(paused), table.result["score_terms"]["rows"][0])
        with genome, self.assertRaisesRegex(RuntimeError, "original GenomeTables block"):
            next(paused)

    def audit(self, **options):
        response = call_operation("genomi.invoke", {
            "tool": "prs.check_score_overlap",
            "params": {**self.params, **options},
        })
        return present_result("genomi.invoke", response)

    def test_contribution_rows_include_the_indexed_call_without_changing_eligibility(self):
        source = Path(self._home_tmp.name) / "sample.vcf"
        source.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh38\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            '##FORMAT=<ID=DP,Number=1,Type=Integer,Description="Depth">\n'
            '##FORMAT=<ID=GQ,Number=1,Type=Integer,Description="Quality">\n'
            '##FORMAT=<ID=FT,Number=1,Type=String,Description="Genotype filter">\n'
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            "1\t100\t.\tA\tC\t90\tPASS\t.\tGT:DP:GQ:FT\t0|1:38:71:PASS\n"
            "1\t200\t.\tG\tT\t20\tPASS\t.\tGT:DP:GQ:FT\t0/1:4:11:LowDP\n"
            "1\t300\t.\tA\tG\t80\tPASS\t.\tGT:DP:GQ\t0/0:31:52\n"
            "1\t400\t.\tT\tA\t.\tPASS\t.\tGT:DP\t./.:0\n"
        )
        create_active_genome_index(source, parallel_workers=1, reuse_existing=False)
        self._select_approved_agi(source)
        review = self.audit(output=str(self.output), limit=6)
        rows = review["score_terms"]["rows"]
        self.assertEqual(rows, json.loads(self.output.read_bytes())["score_terms"]["rows"][:6])
        hit, zero, absent, failed, repeat, no_call = rows
        call = hit["sample_record"]
        self.assertEqual(
            (call["chrom"], call["pos"], call["end"], call["ref"], call["alt"], call["genotype"]),
            ("1", 100, 100, "A", "C", "0|1"),
        )
        self.assertEqual((call["filter"], call["sample_filter"]), ("PASS", "PASS"))
        self.assertEqual((call["depth"], call["genotype_quality"]), (38, 71))
        self.assertEqual(hit["effect_allele_dosage"], 1)
        self.assertEqual(repeat["sample_record"], call)
        self.assertNotEqual(hit["source_row_number"], repeat["source_row_number"])
        self.assertEqual((zero["sample_record"]["genotype"], zero["effect_allele_dosage"]), ("0/0", 0))
        self.assertEqual((absent["reason"], absent.get("sample_record")), ("no_record_at_locus", None))
        self.assertEqual((failed["reason"], failed["sample_record"]["sample_filter"]), ("genotype_filter_fail", "LowDP"))
        self.assertEqual((no_call["reason"], no_call["sample_record"]["genotype"]), ("no_call", "./."))
        for row in (absent, failed, no_call):
            self.assertIsNone(row.get("effect_allele_dosage"))
            self.assertIsNone(row.get("contribution"))

    def test_full_selection_matches_the_complete_walk(self):
        for status, order in (("all", "score_file"), ("unresolved", "absolute_weight"),
                              ("matched", "absolute_contribution")):
            with self.subTest(status=status):
                opts = dict(term_status=status, order_by=order, limit=3)
                first = self.audit(output=str(self.output), **opts)
                self.assertEqual(len(first["score_terms"]["rows"]), 3)
                saved = self.output.read_bytes()
                receipt = first["score_terms_export"]
                self.assertEqual(receipt["sha256"], hashlib.sha256(saved).hexdigest())
                self.assertEqual(receipt["size_bytes"], len(saved))
                self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
                payload = json.loads(saved)
                selected = payload["score_terms"]
                self.assertEqual(receipt["row_count"], selected["total"])
                self.assertEqual(selected["term_status"], status)
                self.assertEqual(selected["order_by"], order)
                self.assertEqual(payload["sample_qc"], first["sample_qc"])
                self.assertEqual(payload["status"], first["status"])
                self.assertEqual(payload["agi_snapshot_id"], context.active_accessible_agi_record()["agi_snapshot_id"])
                observations = payload["evidence_envelope"]["observations"]
                self.assertEqual(observations["returned_term_count"], selected["total"])
                self.assertEqual(first["evidence_envelope"]["observations"]["returned_term_count"], 3)
                rows = []
                while len(rows) < selected["total"]:
                    page = self.audit(offset=len(rows), **opts)["score_terms"]
                    self.assertTrue(page["rows"])
                    rows.extend(page["rows"])
                self.assertEqual(selected["rows"], rows)
                self.assertEqual(len({r["source_row_number"] for r in rows}), len(rows))
                self.output.unlink()

    def test_full_save_starts_at_the_declared_default_position(self):
        # Clients can send schema defaults explicitly when constructing requests.
        implicit = self.output.with_name("implicit.json")
        first = self.audit(output=str(implicit), limit=2)
        explicit = self.audit(output=str(self.output), offset=0, limit=2)
        before = json.loads(implicit.read_bytes())
        after = json.loads(self.output.read_bytes())
        self.assertEqual(explicit["score_terms"]["rows"], first["score_terms"]["rows"])
        self.assertEqual(after["score_terms"], before["score_terms"])
        self.assertEqual(after["sample_qc"], before["sample_qc"])
        self.assertEqual(explicit["score_terms_export"]["row_count"], len(after["score_terms"]["rows"]))
        self.assertGreater(len(after["score_terms"]["rows"]), 2)

    def test_background_review_retains_the_receipt_without_repeating_the_write_on_replay(self):
        # A uniform set of matched fields permits lossless compact presentation.
        settings = {**self.params, "output": str(self.output), "limit": 25, "term_status": "matched"}
        with mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1", GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS="60"):
            preview = self.tool("genomi.invoke", tool="prs.check_score_overlap", params=settings, view="compact")
        receipt = preview["score_terms_export"]
        self.assertEqual(receipt["row_count"], 28)
        self.assertEqual(hashlib.sha256(self.output.read_bytes()).hexdigest(), receipt["sha256"])
        self.output.unlink()
        trace = preview["full_trace"]
        replay = self.tool(trace["operation"], **trace["params"])["operation_result"]
        self.assertEqual(replay["score_terms_export"], receipt)
        self.assertFalse(self.output.exists())

    def test_export_is_explicit_and_never_overwrites(self):
        op = next(op for op in all_operations() if op["name"] == "prs.check_score_overlap")
        self.assertEqual(op["annotations"]["operationScope"], "write")
        self.assertTrue(op["annotations"]["mutating"])
        self.assertIsNone(self.audit().get("score_terms_export"))
        self.assertFalse(self.output.exists())
        earlier = b"Earlier review"
        self.output.write_bytes(earlier)
        with self.assertRaises(OperationError):
            self.audit(output=str(self.output))
        self.assertEqual(self.output.read_bytes(), earlier)
        self.output.unlink()
        for option in ({"offset": 1}, {"cursor": "earlier"}):
            with self.subTest(option=option), self.assertRaises(OperationError) as raised:
                self.audit(output=str(self.output), **option)
            self.assertEqual(raised.exception.code, "invalid_params")
            self.assertFalse(self.output.exists())

    def test_interrupted_stream_leaves_no_partial_result(self):
        from genomi.capabilities.prs import accounting

        def fail(*args, **kwargs):
            yield {}
            raise OSError("disk full")

        folder = self.output.parent / "outputs"
        folder.mkdir()
        with mock.patch.object(accounting, "term_rows", fail), self.assertRaises(OperationError):
            self.audit(output=str(folder / self.output.name))
        self.assertEqual(list(folder.iterdir()), [])

    def test_withdrawing_approval_during_the_write_stops_publication(self):
        from genomi.capabilities.prs import accounting

        rows = accounting.term_rows
        agi_id = context.active_accessible_agi_record()["agi_id"]

        def withdraw(*args, **kwargs):
            yield from rows(*args, **kwargs)
            call_operation("active_genome_index.revoke_access", {"agi_id": agi_id})

        with mock.patch.object(accounting, "term_rows", withdraw), self.assertRaises(OperationError):
            self.audit(output=str(self.output))
        self.assertIsNone(context.active_accessible_agi_record())
        self.assertFalse(self.output.exists())
