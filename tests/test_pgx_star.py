from __future__ import annotations

import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from genomi.capabilities.pharmacogenomics import clinpgx, fda_pgx, pgxdb
from genomi.capabilities.pharmacogenomics.pgx_star import call_star_alleles
from genomi.operations import call_operation
from tests.support.runtime.genomi import GenomiRuntimeTestCase


class MedicationMarkerTests(GenomiRuntimeTestCase):
    def _review(self, *samples, third="0/0", third_chrom="10", extra="", **params):
        vcf = self.genomi_home.parent / "markers.vcf"
        vcf.write_text(
            "##fileformat=VCFv4.2\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            "10\t94761900\trs12248560\tC\tT\t.\tPASS\t.\tGT:DP:GQ\t0/0:40:40\n"
            + "".join(f"10\t94780653\trs4244285\tG\tA,T\t.\tPASS\t.\tGT:DP:GQ:FT\t{gt}\n" for gt in samples)
            + extra
            + f"{third_chrom}\t94781859\trs4986893\tG\tA\t.\tPASS\t.\tGT:DP:GQ\t{third}:40:40\n"
        )
        parsed = call_operation("genomi.parse_source", {"source": str(vcf), "genome_build": "GRCh38"})
        self.assertEqual(parsed["status"], "completed", parsed)
        with ExitStack() as stack:
            for source, name in [
                (clinpgx, "lookup_clinpgx"), (pgxdb, "lookup_pgxdb"), (fda_pgx, "lookup_fda_pgx")
            ]:
                stack.enter_context(patch.object(source, name, return_value={"status": "completed"}))
            review = call_operation("genomi.invoke", {
                "tool": "pharmacogenomics.review_medication",
                "params": {"drug": "fixture", "gene": "CYP2C19", "include_active_genome_index": True, **params},
            })
        return review["sample_evidence"]["star_allele_calls"][0]

    def test_each_marker_contributes_one_diploid_genotype(self):
        for rows in [
            ["0/1:40:40:PASS"],
            ["0/1:40:40:PASS"] * 2,
            ["1/0:20:30:PASS", "0/1:40:40:PASS"],
        ]:
            with self.subTest(rows=rows):
                result = self._review(*rows)
                marker = result["marker_calls"][0]
                self.assertEqual(len(marker["sample_calls"]), len(rows))
                self.assertEqual(marker["effect_allele_count"], 1)
                self.assertEqual([a["star_allele"] for a in result["called_star_alleles"]], ["*2"])
                self.assertEqual(result["diplotype"]["possible_diplotype"], "*2/*1")
                self.assertEqual(result["diplotype"]["predicted_phenotype"], "intermediate_metabolizer")

    def test_ambiguous_and_weak_rows_do_not_support_star_calls(self):
        for rows in [
            ["0/1:40:40:PASS", "1/1:40:40:PASS"],
            ["1/1:40:40:PASS", "0/1:40:40:PASS"],
            ["1|0:40:40:PASS", "0|1:40:40:PASS"],
            ["1:40:40:PASS"], ["0/0/1:40:40:PASS"], ["0/2:40:40:PASS"],
            ["0/1:0:0:PASS"], ["0/1:9:40:PASS"], ["0/1:40:19:PASS"],
            ["0/1:.:40:PASS"], ["0/1:40:.:PASS"], ["0/1:40:40:LowQ"],
        ]:
            with self.subTest(rows=rows):
                result = self._review(*rows, limit=1)
                self.assertIsNone(result["marker_calls"][0]["effect_allele_count"])
                self.assertEqual(result["called_star_alleles"], [])
                self.assertIsNone(result["diplotype"]["predicted_phenotype"])
                self.assertIsNone(result["diplotype"]["possible_diplotype"])
                self.assertEqual(result["diplotype"]["marker_support_status"], "marker_evidence_only")

    def test_quality_overrides_and_ambiguous_marker_combinations(self):
        supported = self._review("0/1:9:19:PASS", min_depth=9, min_genotype_quality=19)
        self.assertEqual(supported["diplotype"]["possible_diplotype"], "*2/*1")
        for gt in ["0/1", "1/1", "0/2"]:
            with self.subTest(gt=gt):
                result = self._review(f"{gt}:40:40:PASS", third="0/1")
                self.assertIsNone(result["diplotype"]["possible_diplotype"])
                self.assertIsNone(result["diplotype"]["predicted_phenotype"])

    def test_reconciles_phase_and_conflicting_rows_without_an_identifier(self):
        contradictory = self._review(
            "0/1:40:40:PASS", extra="10\t94780653\t.\tG\tA\t.\tPASS\t.\tGT:DP:GQ\t1/1:40:40\n"
        )
        self.assertEqual(contradictory["marker_calls"][0]["evidence_status"], "conflicting_genotypes")
        self.assertIsNone(contradictory["diplotype"]["possible_diplotype"])
        phased = self._review("1|0:40:40:PASS", third="0|1")
        self.assertEqual(phased["diplotype"]["possible_diplotype"], "*2/*3")
        cis = self._review("1|0:40:40:PASS", third="1|0")
        self.assertIsNone(cis["diplotype"]["possible_diplotype"])
        self.assertIsNone(cis["diplotype"]["predicted_phenotype"])
        unrelated = self._review("1|0:40:40:PASS", third="0|1", third_chrom="11")
        self.assertIsNone(unrelated["diplotype"]["possible_diplotype"])
        self.assertIsNone(unrelated["diplotype"]["predicted_phenotype"])

    def test_split_marker_uses_one_genotype_with_or_without_the_second_identifier(self):
        effect = "10\t94780653\trs4244285\tG\tA\t.\tPASS\t.\tGT:DP:GQ\t0|1:40:40\n"
        for rsid in ("rs4244285", "."):
            sibling = f"10\t94780653\t{rsid}\tG\tT\t.\tPASS\t.\tGT:DP:GQ\t0|0:40:40\n"
            for rows in (effect + sibling, sibling + effect):
                with self.subTest(rsid=rsid, rows=rows):
                    result = self._review(extra=rows, limit=1)
                    marker = result["marker_calls"][0]
                    self.assertEqual(marker["evidence_status"], "observed_effect_allele")
                    self.assertEqual(marker["effect_allele_count"], 1)
                    self.assertEqual(len(marker["sample_calls"]), 2 if rsid != "." else 1)
                    self.assertEqual(result["diplotype"]["possible_diplotype"], "*2/*1")
        sibling = "10\t94780653\trs4244285\tG\tT\t.\tPASS\t.\tGT:DP:GQ\t0|0:40:40\n"
        trans = self._review(extra=sibling + effect, third="1|0", limit=1)
        self.assertEqual(trans["diplotype"]["possible_diplotype"], "*2/*3")
        cis = self._review(extra=effect + sibling, third="0|1", limit=1)
        self.assertIsNone(cis["diplotype"]["possible_diplotype"])

    def test_no_call_is_never_a_zero_count_at_a_marker(self):
        partial = "10\t94780653\t{}\tG\tA\t.\tPASS\t.\tGT:DP:GQ\t1|.:40:40\n"
        for samples, rsid in [((), "rs4244285"), (("0|1:40:40:PASS",), "rs4244285"), (("0|1:40:40:PASS",), ".")]:
            with self.subTest(samples=samples, rsid=rsid):
                result = self._review(*samples, extra=partial.format(rsid), limit=1)
                marker = result["marker_calls"][0]
                self.assertEqual(marker["evidence_status"], "no_call")
                self.assertIsNone(marker["effect_allele_count"])
                for row in marker["sample_calls"]:
                    if row.get("issue") == "no_call":
                        self.assertIsNone(row["effect_allele_count"])
                self.assertEqual(result["called_star_alleles"], [])
                self.assertIsNone(result["diplotype"]["possible_diplotype"])

    def test_split_third_allele_cannot_confirm_a_biallelic_marker(self):
        effect = "10\t94780653\trs4244285\tG\tA\t.\tPASS\t.\tGT:DP:GQ\t0|1:40:40\n"
        for rsid in ("rs4244285", "."):
            for metrics in ("40:40", "1:1"):
                with self.subTest(rsid=rsid, metrics=metrics):
                    sibling = f"10\t94780653\t{rsid}\tG\tT\t.\tPASS\t.\tGT:DP:GQ\t1|0:{metrics}\n"
                    result = self._review(extra=effect + sibling, limit=1)
                    self.assertIsNone(result["marker_calls"][0]["effect_allele_count"])
                    self.assertIsNone(result["diplotype"]["possible_diplotype"])


class PGxStarAlleleTests(unittest.TestCase):
    def setUp(self) -> None:
        # Isolate from any pre-existing ~/.genomi state so tests that assert
        # "no Active Genome Index selected" behavior are not polluted by an
        # active run left over from real Genomi parses in this account.
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self._env_patch = patch.dict(
            os.environ,
            {
                "GENOMI_HOME": self._tmpdir.name,
                "GENOMI_CONTEXT": "",
                "GENOMI_SESSION_ID": "",
                "GENOMI_CONTEXT_POLICY": "explicit",
            },
        )
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)

    def test_cyp2c19_common_markers_infer_intermediate_metabolizer(self) -> None:
        def fake_lookup(*, rsid, **_kwargs):
            records = {
                "rs4244285": {"genotype": "0/1", "ref": "G", "alt": "A", "observed_alleles": ["G", "A"]},
                "rs4986893": {"genotype": "0/0", "ref": "G", "alt": "A", "observed_alleles": ["G", "G"]},
                "rs12248560": {"genotype": "0/0", "ref": "C", "alt": "T", "observed_alleles": ["C", "C"]},
            }
            return {
                "sample_context": {
                    "count": 1,
                    "matches": [
                        {
                            "rsid": rsid,
                            "filter": "PASS",
                            "depth": 40,
                            "genotype_quality": 40,
                            "agi_source_format": "vcf",
                            "agi_id": "genome-1",
                            **records[rsid],
                        }
                    ],
                },
                "public_context": {},
                "warnings": [],
            }

        with patch("genomi.capabilities.pharmacogenomics.pgx_star.variant_lookup.lookup_variant", side_effect=fake_lookup) as lookup:
            result = call_star_alleles(gene="CYP2C19")

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["genome_build"], "GRCh38")
        self.assertEqual(result["called_star_alleles"][0]["star_allele"], "*2")
        self.assertEqual(result["marker_calls"][0]["effect_allele_count"], 1)
        self.assertEqual(result["marker_calls"][0]["sample_calls"][0]["chrom"], None)
        self.assertEqual(result["marker_calls"][1]["evidence_status"], "observed_reference_or_other_allele")
        self.assertEqual(result["diplotype"]["possible_diplotype"], "*2/*1")
        self.assertEqual(result["diplotype"]["predicted_phenotype"], "intermediate_metabolizer")
        self.assertEqual(result["diplotype"]["marker_support_status"], "common_marker_subset_observed")
        self.assertEqual(lookup.call_count, 3)

    def test_array_observed_alleles_call_effect_allele(self) -> None:
        def fake_lookup(*, rsid, **_kwargs):
            if rsid == "rs4244285":
                matches = [
                    {
                        "genotype": "AG",
                        "record_kind": "array_call",
                        "filter": "PASS",
                        "observed_alleles": ["A", "G"],
                        "ref": None,
                        "alt": None,
                    }
                ]
            else:
                matches = [
                    {
                        "genotype": "GG" if rsid == "rs4986893" else "CC",
                        "record_kind": "array_call",
                        "filter": "PASS",
                        "observed_alleles": ["G", "G"] if rsid == "rs4986893" else ["C", "C"],
                        "ref": None,
                        "alt": None,
                    }
                ]
            return {"sample_context": {"count": 1, "matches": matches}, "public_context": {}, "warnings": []}

        with patch("genomi.capabilities.pharmacogenomics.pgx_star.variant_lookup.lookup_variant", side_effect=fake_lookup):
            result = call_star_alleles(gene="cyp2c19")

        self.assertEqual(result["marker_calls"][0]["effect_allele_count"], 1)
        self.assertEqual(result["called_star_alleles"][0]["star_allele"], "*2")

    def test_bare_letter_genotype_without_agi_observation_is_not_called(self) -> None:
        def fake_lookup(*, rsid, **_kwargs):
            records = {
                "rs4244285": {"genotype": "AG", "ref": "G", "alt": "A"},
                "rs4986893": {"genotype": "GG", "ref": "G", "alt": "A"},
                "rs12248560": {"genotype": "CC", "ref": "C", "alt": "T"},
            }
            return {
                "sample_context": {"count": 1, "matches": [records[rsid]]},
                "public_context": {},
                "warnings": [],
            }

        with patch("genomi.capabilities.pharmacogenomics.pgx_star.variant_lookup.lookup_variant", side_effect=fake_lookup):
            result = call_star_alleles(gene="cyp2c19")

        self.assertIsNone(result["marker_calls"][0]["effect_allele_count"])
        self.assertEqual(result["marker_calls"][0]["evidence_status"], "no_call")
        self.assertEqual(result["called_star_alleles"], [])

    def test_numeric_genotype_without_agi_observation_is_not_called(self) -> None:
        def fake_lookup(*, rsid, **_kwargs):
            records = {
                "rs4244285": {"genotype": "0/1", "ref": "G", "alt": "A"},
                "rs4986893": {"genotype": "0/0", "ref": "G", "alt": "A"},
                "rs12248560": {"genotype": "0/0", "ref": "C", "alt": "T"},
            }
            return {
                "sample_context": {"count": 1, "matches": [records[rsid]]},
                "public_context": {},
                "warnings": [],
            }

        with patch("genomi.capabilities.pharmacogenomics.pgx_star.variant_lookup.lookup_variant", side_effect=fake_lookup):
            result = call_star_alleles(gene="cyp2c19")

        self.assertIsNone(result["marker_calls"][0]["effect_allele_count"])
        self.assertEqual(result["marker_calls"][0]["evidence_status"], "no_call")
        self.assertEqual(result["called_star_alleles"], [])

    def test_called_star_alleles_preserve_genotype_support_status(self) -> None:
        def fake_lookup(*, rsid, **_kwargs):
            records = {
                "rs4244285": {
                    "sample_context": {"count": 1, "matches": [{"genotype": "0/1", "ref": "G", "alt": "A", "observed_alleles": ["G", "A"]}]},
                    "support_context": {
                        "genotype_support": [
                            {"support_status": "supported", "evidence_class": "exact_locus_genotype"}
                        ]
                    },
                },
                "rs4986893": {"sample_context": {"count": 1, "matches": [{"genotype": "GG", "ref": "G", "alt": "A", "observed_alleles": ["G", "G"]}]}},
                "rs12248560": {"sample_context": {"count": 1, "matches": [{"genotype": "CC", "ref": "C", "alt": "T", "observed_alleles": ["C", "C"]}]}},
            }
            for match in records[rsid]["sample_context"]["matches"]:
                match.update(filter="PASS", depth=40, genotype_quality=40)
            return {**records[rsid], "public_context": {}, "warnings": []}

        with patch("genomi.capabilities.pharmacogenomics.pgx_star.variant_lookup.lookup_variant", side_effect=fake_lookup):
            result = call_star_alleles(gene="CYP2C19")

        self.assertEqual(result["marker_calls"][0]["genotype_support"][0]["support_status"], "supported")
        self.assertEqual(result["called_star_alleles"][0]["genotype_support"][0]["support_status"], "supported")

    def test_unsupported_gene_is_explicit(self) -> None:
        result = call_star_alleles(gene="CYP2D6")

        self.assertEqual(result["status"], "unsupported_gene")
        self.assertIn("CYP2C19", result["implemented_marker_definition_genes"])

    def test_internal_helper_without_active_index_does_not_report_not_observed(self) -> None:
        with patch("genomi.capabilities.pharmacogenomics.pgx_star.variant_lookup.lookup_variant") as lookup:
            result = call_star_alleles(gene="CYP2C19", include_active_genome_index=False)

        self.assertEqual(result["status"], "no_sample_context")
        self.assertEqual(result["marker_calls"][0]["evidence_status"], "no_active_genome_index_selected")
        self.assertIsNone(result["marker_calls"][0]["effect_allele_count"])
        self.assertEqual(result["diplotype"]["possible_diplotype"], None)
        self.assertEqual(result["diplotype"]["predicted_phenotype"], None)
        self.assertEqual(result["diplotype"]["marker_support_status"], "no_sample_context")
        self.assertIn("active_genome_index", result["missing_inputs"])
        lookup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
