"""Synthetic coefficients with the formula declaration from PGS000159."""

import json
from pathlib import Path
from unittest import mock

from genomi.capabilities.prs import pgs_catalog, score_source, scoring_files
from genomi.operations import call_operation
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase


PRODUCT = "Odds Ratio over expected risk"
HEADER = "chr_name\tchr_position\teffect_allele\tother_allele\teffect_weight"
ROW = "1\t100\tG\tA\t1.5"


class ScoreWeightTypeTests(PolygenicScoreTestBase):
    def setUp(self):
        super().setUp()
        self.path = Path(self._home_tmp.name) / "score.txt"
        self.params = {"pgs_id": "PGS900001", "scoring_file": str(self.path)}

    def _write(self, declaration, header=HEADER, row=ROW):
        self.path.write_text(f"#genome_build=GRCh38\n{declaration}\n{header}\n{row}\n")

    def test_product_is_rejected_before_any_additive_terms_are_returned(self):
        self._write(f"#weight_type={PRODUCT}")
        with self.assertRaises(score_source.UnsupportedScoreFormula):
            score_source.parse_scoring_file(self.path)
        result = call_operation("prs.import_scoring_file", self.params)
        self.assertEqual(result["status"], "invalid_scoring_file")
        self.assertEqual(result["reason"], "unsupported_score_formula")
        self.assertEqual(result["weight_type"], PRODUCT)
        self.assertEqual(call_operation("prs.list_imported_scores")["score_count"], 0)

    def test_each_declaration_is_checked_including_per_row_weights(self):
        for declaration in (
            "#Weight Type: ODDS RATIO  over Expected Risk\n#weight_type=beta",
            "#weight_type=Multiplicative",
            "#weight_type=OR",
            "#weight_type=Hazard Ratio",
            "#weight_type=Dominant",
            "#weight_type=Recessive effect",
            "#weight_type=Haplotype",
            "#weight_type=Odds Ratio per allele",
            "#weight_type=adjusted OR",
        ):
            with self.subTest(declaration=declaration):
                self._write(declaration)
                result = call_operation("prs.import_scoring_file", self.params)
                self.assertEqual(result["reason"], "unsupported_score_formula")
        self._write("#weight_type=beta", HEADER + "\tweight_type", ROW + "\t" + PRODUCT)
        self.assertEqual(call_operation("prs.import_scoring_file", self.params)["reason"], "unsupported_score_formula")

    def test_conditional_term_cannot_be_applied_unconditionally(self):
        for value in ("IF rs2=G/G", "only when no other allele is present"):
            self._write("", HEADER + "\tinclusion_criteria", ROW + "\t" + value)
            result = call_operation("prs.import_scoring_file", self.params)
            self.assertEqual(result["status"], "invalid_scoring_file")
        self._write("", HEADER + "\tinclusion_criteria", ROW + "\tNA")
        self.assertEqual(call_operation("prs.import_scoring_file", self.params)["status"], "completed")

    def test_additive_and_unspecified_weights_retain_coefficients(self):
        for weight in ("beta", "log(OR)", "ln(HR)", "NR", "log odds ratio per allele"):
            with self.subTest(weight=weight):
                self._write(f"#weight_type={weight}")
                parsed = score_source.parse_scoring_file(self.path)
                self.assertEqual(parsed["metadata"]["weight_type"], weight)
                self.assertEqual(parsed["variants"][0]["effect_weight"], 1.5)

    def test_catalog_declaration_is_checked_before_cache_reuse_or_download(self):
        self._write("#weight_type=beta")
        self.assertEqual(call_operation("prs.import_scoring_file", self.params)["status"], "completed")
        metadata = {
            "id": "PGS900001", "genome_build": "GRCh38", "weight_type": PRODUCT,
            "ftp_scoring_file": "https://example.test/PGS900001.txt.gz",
        }
        with (
            mock.patch.object(pgs_catalog, "fetch_rest_metadata", return_value=metadata),
            mock.patch.object(scoring_files, "_download_source") as download,
        ):
            result = call_operation("prs.import_scoring_file", {"pgs_id": "PGS900001"})
            self.assertEqual(result["reason"], "unsupported_score_formula")
            download.assert_not_called()

    def test_cached_formula_blocks_overlap_scoring_and_panel_import(self):
        self._write("#weight_type=beta")
        installed = call_operation("prs.import_scoring_file", self.params)
        path = Path(installed["score_cache"]["manifest_path"])
        original = path.read_text()
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        for key in ("scoring_file_metadata", "pgs_catalog_metadata"):
            manifest = json.loads(original)
            manifest[key]["weight_type"] = PRODUCT
            path.write_text(json.dumps(manifest))
            inventory = call_operation("prs.list_imported_scores")
            self.assertEqual(inventory["score_count"], 0)
            self.assertEqual(inventory["unavailable_scores"][0]["reason"], "unsupported_score_formula")
            for tool in ("prs.check_score_overlap", "prs.calculate_score", "prs.import_reference_genotypes"):
                with self.subTest(key=key, tool=tool):
                    result = call_operation(tool, {"pgs_id": "PGS900001"})
                    self.assertEqual(result["status"], "requires_score_import")
                    self.assertEqual(result["score_cache_status"]["validation"]["reason"], "unsupported_score_formula")
