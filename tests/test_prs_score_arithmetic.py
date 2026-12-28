"""Finite coefficients can still overflow when applied to an approved sample."""

import json
import sys
from pathlib import Path

from genomi.operations import call_operation
from genomi.tables import GenomeTables, TableError
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase


class ScoreArithmeticTests(PolygenicScoreTestBase):
    def setUp(self):
        super().setUp()
        self._select_approved_agi(self._write_indexed_vcf("calls.vcf"))
        self.params = {"pgs_id": "PGS900001", "min_score_variants": 1}
        self.output = Path(self._home_tmp.name) / "review.json"

    def _load(self, *rows):
        path = self._write_scoring_file()
        path.write_text(
            "hm_chr\thm_pos\teffect_allele\tother_allele\teffect_weight\n"
            + "".join(f"1\t{pos}\t{alleles}\t{weight}\n" for pos, alleles, weight in rows)
        )
        result = call_operation("prs.import_scoring_file", {
            "pgs_id": self.params["pgs_id"], "scoring_file": str(path), "force": True,
        })
        self.assertEqual(result["status"], "completed")

    def test_overflow_blocks_the_entire_review_and_calculation(self):
        twice = (100, "C\tA", 5e307)
        once = (200, "G\tT", 1e308)
        for case, rows in (
            ("individual dosage", [(100, "C\tA", -1e308)]),
            ("matched absolute weights", [once, once]),
            ("matched plus missing absolute weights", [once, (700, "C\tA", -1e308)]),
            ("sum of finite contributions", [twice, twice]),
        ):
            with self.subTest(case=case):
                self._load(*rows)
                # The selected page itself contains no overflowing term.
                audit = call_operation("prs.check_score_overlap", {
                    **self.params, "term_status": "excluded", "output": str(self.output),
                })
                self.assertFalse(self.output.exists())
                with GenomeTables() as genome, self.assertRaises(TableError) as blocked:
                    genome.check_score_overlap(**self.params)
                for result in (audit, blocked.exception.result, call_operation("prs.calculate_score", self.params)):
                    self.assertEqual(result["status"], "out_of_scope_for_input")
                    self.assertEqual(result["reason"], "score_arithmetic_overflow")
                    self.assertEqual(result["evidence_envelope"]["answer_readiness"], "cannot_answer_yet")
                    json.dumps(result, allow_nan=False)

    def test_large_finite_terms_survive_export_and_cancellation(self):
        for case, rows, expected in (
            ("one copy", [(200, "G\tT", sys.float_info.max)], sys.float_info.max),
            ("zero copies", [(300, "G\tA", sys.float_info.max)], 0.0),
            ("large partial sum", [(100, "C\tA", weight) for weight in (5e307, 5e307, -5e307)], 1e308),
        ):
            with self.subTest(case=case):
                self._load(*rows)
                with GenomeTables() as genome:
                    table = genome.check_score_overlap(**self.params)
                    self.assertEqual(len(table), len(rows))
                    self.assertEqual(list(table), table.result["score_terms"]["rows"])
                    self.assertEqual(table.metadata["sample_qc"]["absolute_weight_coverage"]["fraction"], 1.0)
                result = call_operation("prs.calculate_score", self.params)
                self.assertEqual(result["score_result"]["raw_weighted_score"], expected)
                json.dumps(result, allow_nan=False)

    def test_unrepresentable_bounds_preserve_the_measured_score(self):
        for weight in (-1e308, 1e308):
            with self.subTest(weight=weight):
                self._load((100, "C\tA", 0.5), (700, "C\tA", weight))
                result = call_operation("prs.calculate_score", self.params)
                score = result["score_result"]
                self.assertEqual(score["raw_weighted_score"], 1.0)
                self.assertEqual(score["unresolved_contribution_bounds"], {"status": "score_arithmetic_overflow"})
                json.dumps(result, allow_nan=False)
