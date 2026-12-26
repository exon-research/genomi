"""Follow an audit through the public tools using synthetic scores and calls."""

import json
from pathlib import Path
from unittest.mock import patch

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.capabilities.prs import harmonize, scorer
from genomi.operations import call_operation
from genomi.runtime import context
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase
from tests.support.capabilities.prs_reference import ReferenceWorld
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


AUDIT = "prs.check_score_overlap"
CALCULATE = "prs.calculate_score"
SCORE = "PGS900073"


class ScoreContextTests(McpTrajectoryMixin, PolygenicScoreTestBase):
    def _import(self, rows, build="GRCh38"):
        path = Path(self._home_tmp.name) / "weights.txt"
        path.write_text(
            f"#genome_build={build}\n"
            "chr_name\tchr_position\teffect_allele\tother_allele\teffect_weight\n"
            + "\n".join(rows) + "\n"
        )
        result = call_operation(
            "prs.import_scoring_file", {"pgs_id": SCORE, "scoring_file": str(path), "genome_build": build}
        )
        self.assertEqual(result["status"], "completed")
        return Path(result["score_cache"]["score_dir"])

    def _action(self, audit):
        self.assertEqual(audit["next_actions"], audit["evidence_envelope"]["next_actions"])
        action, = audit["next_actions"]
        self.assertEqual(action["operation"], CALCULATE)
        return action

    def test_nonactive_sample_and_actual_settings_survive_export_and_continuation(self):
        directory = self._import([
            "1\t100\tC\tG\t0.25", "2\t100\tA\tT\t1", "chr1\t100\tG\tC\t-0.5",
            "1\t400\tT\tC\t3", "1\t100\tC\tG\t0.75", "1\t900\tA\tC\t2",
        ], build="GRCh37")
        sample = Path(self._home_tmp.name) / "multiallelic.vcf"
        sample.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh37\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            "1\t100\t.\tA\tC,G\t.\tPASS\t.\tGT\t1/2\n"
            "1\t400\t.\tC\tT\t.\tPASS\t.\tGT\t0/0\n"
            "2\t100\t.\tT\tA\t.\tPASS\t.\tGT\t0/1\n"
        )
        create_active_genome_index(sample, parallel_workers=1, reuse_existing=False)
        self._select_approved_agi(sample, genome_build="GRCh37")
        target = context.active_agi_record()
        self._select_approved_agi(self._write_indexed_vcf("other.vcf"))
        self.assertNotEqual(context.active_agi_record()["agi_id"], target["agi_id"])

        controls = {
            "min_score_variants": 5, "min_score_overlap": 0.8,
            "moderate_score_overlap": 0.85, "high_score_overlap": 0.95,
            "skip_ambiguous_palindromic": False,
        }
        selection = dict(controls, term_status="matched", order_by="absolute_contribution", limit=1)
        output = sample.with_suffix(".json")
        first = self.tool(AUDIT, agi_path=target["agi_path"], score_dir=str(directory),
                          genome_build="hg19", output=str(output), **selection)
        self.assertEqual(first["status"], "low_overlap")
        saved = json.loads(output.read_bytes())
        action = self._action(first)
        self.assertEqual(action["params"], {
            "agi_id": target["agi_id"], "pgs_id": SCORE, "genome_build": "GRCh37", **controls,
        })
        self.assertEqual(saved["evidence_envelope"]["next_actions"], [action])
        self.assertEqual([row["contribution"] for row in saved["score_terms"]["rows"]],
                         [1, 0.75, -0.5, 0.25, 0])
        second = self.tool(AUDIT, agi_id=target["agi_id"], pgs_id=SCORE,
                           cursor=first["score_terms"]["next_cursor"], **selection)
        self.assertEqual(second["score_terms"]["continuity"], "verified_cursor")
        self.assertEqual(self._action(second), action)
        output.unlink()
        score = self.tool(action["operation"], **action["params"])
        self.assertFalse(output.exists())
        self.assertEqual(score["status"], "completed")
        self.assertEqual(score["sample_qc"], first["sample_qc"])
        self.assertEqual(score["score_result"]["raw_weighted_score"], 1.5)
        self.assertEqual(score["sample_qc"]["absolute_weight_coverage"]["fraction"], 5.5 / 7.5)
        for result in (first, saved, second, score):
            evidence = result["evidence_envelope"]["observations"]
            self.assertEqual(evidence["overlap_unit"], "additive_score_term")
            self.assertEqual(evidence["min_score_variants"], 5)
            self.assertEqual(evidence["matched_variant_count"], 5)
            self.assertEqual(evidence["score_variant_count"], 6)
            self.assertEqual(evidence["overlap_fraction"], 5 / 6)
            self.assertEqual(evidence["distinct_matched_position_count"], 3)
        self.assertIn("5 matched score terms across 3 distinct GRCh37 positions", score["interpretation"]["summary"])
        context.revoke_agi_access(agi_id=target["agi_id"])
        denied = self.tool(action["operation"], error=True, **action["params"])
        self.assertEqual(denied["error"], "active_genome_index_approval_required")

    def test_explicit_private_score_directory_must_be_reused_for_a_colliding_id(self):
        private = self._import(["1\t100\tC\tA\t2"]).rename(Path(self._home_tmp.name) / "private")
        self._import(["1\t100\tC\tA\t-3"])
        self._select_approved_agi(self._write_indexed_vcf("calls.vcf"))
        request = {"score_dir": str(private), "pgs_id": SCORE, "min_score_variants": 1}
        audit = self.tool(AUDIT, **request)
        action = self._action(audit)
        self.assertEqual(action["required_params"], ["score_dir"])
        self.assertFalse(str(private) in json.dumps(audit))
        incomplete = self.tool(action["operation"], **action["params"])
        self.assertEqual(incomplete["status"], "requires_score_import")
        installed = self.tool(CALCULATE, pgs_id=SCORE, min_score_variants=1)
        self.assertEqual(installed["score_result"]["raw_weighted_score"], -6)
        self._select_approved_agi(self._write_indexed_vcf("changed.vcf", include_positions={400}))
        local = {key: request[key] for key in action["required_params"]}
        score = self.tool(action["operation"], **action["params"], **local)
        self.assertEqual(score["sample_qc"], audit["sample_qc"])
        self.assertEqual(score["score_result"]["raw_weighted_score"], 4)

    def test_default_term_cutoff_and_sample_positions_after_liftover(self):
        self._import([f"1\t{index}\tC\tA\t0.5" for index in range(100, 111)])
        self._select_approved_agi(self._write_indexed_vcf("other-build.vcf"), genome_build="GRCh37")
        with (
            patch.object(scorer, "liftover_preflight", return_value={"status": "available"}),
            patch.object(harmonize, "get_liftover") as lifter,
        ):
            lifter.return_value.lift_position_full.side_effect = lambda chrom, pos: (
                ("1", 100, "+") if pos < 110 else None
            )
            audit = self.tool(AUDIT, pgs_id=SCORE, term_status="excluded")
            action = self._action(audit)
            score = self.tool(action["operation"], **action["params"])
            self.assertEqual(score["score_result"]["raw_weighted_score"], 10)
            self.assertEqual(score["sample_qc"], audit["sample_qc"])
            self.assertEqual(audit["score_terms"]["total"], 1)
            for operation in (AUDIT, CALCULATE):
                blocked = self.tool(operation, pgs_id=SCORE, min_score_variants=11)
                self.assertEqual(blocked["status"], "insufficient_overlap")
                self.assertEqual(blocked["evidence_envelope"]["observations"]["min_score_variants"], 11)
                self.assertEqual(blocked["evidence_envelope"]["observations"]["distinct_matched_position_count"], 1)
        for result in (audit, score):
            observations = result["evidence_envelope"]["observations"]
            self.assertEqual(observations["min_score_variants"], 10)
            self.assertEqual(observations["matched_variant_count"], 10)
            self.assertEqual(observations["distinct_matched_position_count"], 1)
            self.assertEqual(observations["overlap_fraction"], 10 / 11)
        self.assertIn("10 matched score terms across 1 distinct GRCh37 position", score["interpretation"]["summary"])

    def test_reference_comparison_keeps_coefficient_rows_on_a_shared_position(self):
        world = ReferenceWorld(Path(self._home_tmp.name) / "panel")
        world.install_ancestry_panel()
        path = world.write_scoring_file(pgs_id=SCORE)
        with path.open("a") as weights:
            weights.write("1\t100\trs1\tC\tA\t0.25\n1\t100\trs1\tC\tA\t-0.25\n")
        self.tool("prs.import_scoring_file", pgs_id=SCORE, scoring_file=str(path))
        with world.use_local_reference_panel():
            self.tool("prs.import_reference_genotypes", pgs_id=SCORE)
        self._select_approved_agi(world.write_person_vcf("sample.vcf"))
        action = self._action(self.tool(AUDIT, pgs_id=SCORE))
        score = self.tool(action["operation"], **action["params"])
        observations = score["evidence_envelope"]["observations"]
        self.assertEqual(observations["matched_variant_count"], 11)
        self.assertEqual(observations["distinct_matched_position_count"], 9)
        reference = score["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "completed")
        compared = reference["compared_variants"]
        self.assertEqual(compared["count"], 10)
        self.assertEqual(compared["fraction_of_score_variants"], 10 / 12)
        self.assertAlmostEqual(compared["person_score"], world.expected_person_score())
        self.assertAlmostEqual(score["score_result"]["raw_weighted_score"], world.expected_person_score() + 0.3)
        strict = self.tool(CALCULATE, **action["params"], min_compared_variants=11)
        self.assertEqual(strict["score_result"]["reference_distribution"]["status"], "insufficient_compared_variants")
        self.assertEqual(strict["score_result"]["raw_weighted_score"], score["score_result"]["raw_weighted_score"])
