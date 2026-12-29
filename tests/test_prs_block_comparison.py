"""A score can have an unchanged sum while its comparator set changes."""

import hashlib
from pathlib import Path
from unittest.mock import patch

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.operations import call_operation
from genomi.runtime.primary_sequences import PRIMARY
from tests.support.capabilities import prs_reference as panel
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


class BlockComparisonTests(McpTrajectoryMixin, PolygenicScoreTestBase):
    def prepare(
        self, *, block_filter="PASS", depth=20, omit_blocks=(), duplicate_points=False, extra_reference=False,
    ):
        folder = Path(self._home_tmp.name)
        terms = tuple(
            (chrom, 10 * i, "A", alt, alt, "A", 1.0, (0.2, 0.4, 0.3))
            for chrom, count, alt in (("1", 30, "C"), ("2", 3, "G"))
            for i in range(1, count + 1)
        )
        self.enterContext(patch.object(panel, "SCORE_VARIANTS", terms))
        world = panel.ReferenceWorld(folder / "world")
        world.install_ancestry_panel()
        self.enterContext(world.use_local_reference_panel())
        with patch.object(panel, "SCORE_VARIANTS", ()):
            base = world.write_person_vcf("base.vcf").read_text().splitlines()
        score = folder / "score.txt"
        model = ["#HmPOS_build=GRCh38", "hm_chr\thm_pos\teffect_allele\tother_allele\teffect_weight"]
        source = folder / "sample.g.vcf"
        calls = [
            "##fileformat=VCFv4.2",
            "##reference=GRCh38",
            '##INFO=<ID=END,Number=1,Type=Integer,Description="Block end">',
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">',
            '##FORMAT=<ID=GQ,Number=1,Type=Integer,Description="Genotype quality">',
            '##FORMAT=<ID=MIN_DP,Number=1,Type=Integer,Description="Minimum depth">',
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE",
        ]
        for index, (chrom, pos, ref, alt, *_) in enumerate(terms):
            model.append(f"{chrom}\t{pos}\t{alt}\t{ref}\t1")
            if index < 10:
                calls.append(f"{chrom}\t{pos}\t.\tA\t{alt}\t.\tPASS\t.\tGT\t0/1")
            elif chrom not in omit_blocks:
                calls.append(f"{chrom}\t{pos-1}\t.\tA\t<NON_REF>\t.\t{block_filter}\tEND={pos}\tGT:MIN_DP:GQ\t0/0:{depth}:40")
                if duplicate_points:
                    calls.append(f"{chrom}\t{pos}\t.\tA\t{alt}\t.\tPASS\t.\tGT:MIN_DP:GQ\t0/0:20:40")
        if extra_reference:
            model.append("2\t105\tG\tA\t1")
            calls.append("2\t105\t.\tA\tG\t.\tPASS\t.\tGT\t0/0")
        calls.extend(line for line in base if line.startswith("3\t"))
        source.write_text("\n".join(calls) + "\n")
        create_active_genome_index(source, parallel_workers=1, reuse_existing=False)
        self._select_approved_agi(source)
        score.write_text("\n".join(model) + "\n")
        self.assertEqual(call_operation("prs.import_scoring_file", {
            "pgs_id": panel.PGS_ID, "scoring_file": str(score), "genome_build": "GRCh38",
        })["status"], "completed")
        call_operation("prs.import_reference_genotypes", {"pgs_id": panel.PGS_ID})
        lengths = {"1": 50000, "2": 70000}
        self.enterContext(patch.dict(PRIMARY["GRCh38"], {
            key: (n, hashlib.md5(b"A" * n, usedforsecurity=False).hexdigest())
            for key, n in lengths.items()
        }))
        partial, full = folder / "partial.fa", folder / "full.fa"
        partial.write_text(">2\n" + "A" * lengths["2"] + "\n")
        full.write_text(partial.read_text() + ">1\n" + "A" * lengths["1"] + "\n")
        return partial, full

    def test_duplicate_primary_reference_names_block_both_score_operations(self):
        _, full = self.prepare()
        original = full.read_text()
        alias = ">chr1\n" + "A" * 50000 + "\n"
        for order, text in (("first", alias + original), ("last", original + alias)):
            full.write_text(text)
            for operation in ("prs.check_score_overlap", "prs.calculate_score"):
                with self.subTest(order=order, operation=operation):
                    result = self.tool(operation, pgs_id=panel.PGS_ID, reference_fasta=str(full), error=True)
                    self.assertEqual(result["error"], "invalid_params")

    def test_extra_reference_call_outside_the_panel_cannot_clear_missing_panel_sites(self):
        self.prepare(omit_blocks={"1", "2"}, extra_reference=True)
        result = self.tool("prs.calculate_score", pgs_id=panel.PGS_ID)
        self.assertEqual(result["score_result"]["raw_weighted_score"], 10)
        self.assertEqual(result["sample_qc"]["matched_variant_count"], 11)
        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "not_comparable_incomplete_sample_genotypes")
        self.assertEqual(reference["unresolved_in_panel_count"], 23)
        self.assertEqual(reference["matched_in_panel_count"], 10)
        self.assertIsNone(reference.get("percentile"))

    def test_reference_calls_on_one_chromosome_do_not_clear_gaps_on_another(self):
        partial, full = self.prepare(omit_blocks={"1"})
        for sequence in (partial, full):
            result = self.tool("prs.calculate_score", pgs_id=panel.PGS_ID, reference_fasta=str(sequence))
            reference = result["score_result"]["reference_distribution"]
            self.assertEqual(reference["status"], "not_comparable_incomplete_sample_genotypes")
            self.assertEqual(reference["unresolved_in_panel_count"], 20)
            self.assertEqual(reference["matched_in_panel_count"], 13)
            self.assertIsNone(reference.get("z_score"))

    def test_overlapping_point_records_need_concordance_and_retries_preserve_thresholds(self):
        partial, full = self.prepare(duplicate_points=True)
        for sequence, cutoff in ((None, 10), (partial, 14)):
            with self.subTest(sequence=sequence):
                params = dict(pgs_id=panel.PGS_ID, min_score_variants=cutoff, min_compared_variants=34)
                if sequence:
                    params["reference_fasta"] = str(sequence)
                result = self.tool("prs.calculate_score", **params)
                if sequence:
                    self.assertEqual(result["status"], "insufficient_overlap")
                else:
                    comparison = result["score_result"]["reference_distribution"]
                    self.assertEqual(comparison["status"], "not_comparable_unresolved_reference_blocks")
                    self.assertEqual(comparison["unresolved_reference_term_count"], 23)
                retry, = [a for a in result["next_actions"] if a["action"] == "recalculate_with_reference_fasta"]
                self.assertEqual(retry["required_params"], ["reference_fasta"])
                self.assertEqual(retry["params"]["min_score_variants"], cutoff)
                self.assertEqual(retry["params"]["min_compared_variants"], 34)
                final = self.tool(retry["operation"], **retry["params"], reference_fasta=str(full))
                self.assertEqual(final["sample_qc"]["matched_variant_count"], 33)
                comparison = final["score_result"]["reference_distribution"]
                self.assertEqual(comparison["status"], "insufficient_compared_variants")
                self.assertIsNone(comparison.get("percentile"))

    def test_zero_depth_cannot_be_rescued_with_sequence(self):
        self.prepare(depth=0)
        for operation in ("prs.calculate_score", "prs.check_score_overlap"):
            result = self.tool(operation, pgs_id=panel.PGS_ID)
            self.assertEqual(result["sample_qc"]["matched_variant_count"], 10)
            self.assertFalse(any("reference_fasta" in a.get("required_params", []) for a in result["next_actions"]))

    def test_filtered_blocks_cannot_be_rescued_by_assembly_sequence(self):
        _, full = self.prepare(block_filter="LowQual")
        result = self.tool("prs.calculate_score", pgs_id=panel.PGS_ID, reference_fasta=str(full))
        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(result["sample_qc"]["matched_variant_count"], 10)
        self.assertEqual(reference["status"], "not_comparable_unresolved_reference_blocks")
        self.assertEqual(reference["unresolved_reference_term_count"], 23)
        self.assertFalse(any(a["action"] == "check_with_reference_fasta" for a in result["next_actions"]))

    def test_partial_sequence_never_ranks_a_genotype_selected_subset(self):
        partial, full = self.prepare()
        for fasta, unresolved in ((None, 23), (partial, 20), (full, 0)):
            with self.subTest(fasta=fasta):
                params = {"pgs_id": panel.PGS_ID}
                if fasta:
                    params["reference_fasta"] = str(fasta)
                audit = self.tool("prs.check_score_overlap", **params)
                result = self.tool("prs.calculate_score", **params)
                self.assertEqual(result["sample_qc"], audit["sample_qc"])
                self.assertEqual(result["sample_qc"]["matched_variant_count"], 33 - unresolved)
                self.assertEqual(result["score_result"]["raw_weighted_score"], 10)
                reference = result["score_result"]["reference_distribution"]
                if unresolved:
                    self.assertEqual(reference["status"], "not_comparable_unresolved_reference_blocks")
                    self.assertEqual(reference["unresolved_reference_term_count"], unresolved)
                    self.assertEqual(result["evidence_envelope"]["guidance"], [
                        "prs_unresolved_reference_blocks:do_not_state_percentile_or_risk"
                    ])
                    for data in (reference, result["evidence_envelope"]["observations"]):
                        self.assertFalse({"percentile", "z_score"}.intersection(data))
                    for report in (audit, result):
                        action, = [a for a in report["next_actions"] if a["action"] == "check_with_reference_fasta"]
                        self.assertEqual(action["required_params"], ["reference_fasta"])
                        self.assertEqual(action["operation"], "prs.check_score_overlap")
                else:
                    self.assertEqual(reference["status"], "completed")
                    self.assertEqual(reference["compared_variants"]["count"], 33)
                    self.assertEqual(reference["reference_panel"]["sample_count"], 120)
                    self.assertAlmostEqual(reference["percentile"], 17.8, delta=0.1)
