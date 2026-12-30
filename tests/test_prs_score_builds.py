"""PGS coordinates from the public PGS000116 example, with synthetic genotypes.

https://www.pgscatalog.org/downloads/ — Harmonized Files, Additional Columns.
Only one term is used; this fixture does not represent the complete score.
"""

import json
from pathlib import Path

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.operations import call_operation
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase


class ScoreBuildTests(PolygenicScoreTestBase):
    def _import(self, metadata, *, harmonized=True, **params):
        path = Path(self._home_tmp.name) / "example.txt"
        columns = "rsID\tchr_name\tchr_position\teffect_allele\tother_allele\teffect_weight"
        row = "rs1921\t1\t949608\tA\tG\t-0.003965"
        if harmonized:
            columns += "\thm_chr\thm_pos"
            row += "\t1\t1014228"
        path.write_text(f"#pgs_id=PGS900116\n{metadata}\n{columns}\n{row}\n", encoding="utf-8")
        return call_operation(
            "prs.import_scoring_file", {"pgs_id": "PGS900116", "scoring_file": str(path), **params}
        )

    def test_harmonized_term_uses_the_harmonized_assembly_and_position(self):
        result = self._import("#genome_build=GRCh37\n#HmPOS_build=GRCh38")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["source_choice"]["build_evidence"], "hmpos_build")
        vcf = Path(self._home_tmp.name) / "synthetic.vcf"
        vcf.write_text(
            "##fileformat=VCFv4.2\n"
            "##reference=GRCh38\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSYNTHETIC\n"
            "1\t949608\t.\tG\tA\t.\tPASS\t.\tGT\t1/1\n"
            "1\t1014228\trs1921\tG\tA\t.\tPASS\t.\tGT\t0/1\n",
            encoding="utf-8",
        )
        create_active_genome_index(vcf, parallel_workers=1, reuse_existing=False)
        self._select_approved_agi(vcf)
        audit = call_operation("prs.check_score_overlap", {"pgs_id": "PGS900116"})
        term, = audit["score_terms"]["rows"]
        self.assertEqual(term["pos"], 1014228)
        self.assertEqual(term["effect_allele_dosage"], 1)
        self.assertAlmostEqual(term["contribution"], -0.003965)
        # A second explicit file for this ID must be checked before cache reuse.
        failure = self._import("#genome_build=GRCh37\n#HmPOS_build=GRCh38", harmonized=False)
        self.assertEqual(failure["status"], "invalid_scoring_file")

    def test_reported_coordinates_accept_assembly_alias_and_require_liftover(self):
        result = self._import("#genome_build=hg19", harmonized=False, genome_build="GRCh37")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["source_choice"]["build_evidence"], "genome_build")
        self._select_approved_agi(self._write_indexed_vcf("calls.vcf"))
        overlap = call_operation("prs.check_score_overlap", {"pgs_id": "PGS900116"})
        self.assertEqual(overlap["status"], "requires_library_install")
        self.assertEqual(overlap["missing_library"]["library"], "liftover-chains")

    def test_rejects_conflicting_or_unproven_coordinate_builds(self):
        for metadata, harmonized in (
            ("#genome_build=GRCh37", False),
            ("#genome_build=GRCh38\n#HmPOS_build=GRCh37", True),
            ("#genome_build=GRCh37\n#genome_build=GRCh38", False),
            ("#genome_build=GRCh38", True),
            ("#HmPOS_build=NR", True),
            ("#genome_build=CHM13", False),
        ):
            with self.subTest(metadata=metadata):
                result = self._import(metadata, harmonized=harmonized)
                self.assertEqual(result["status"], "invalid_scoring_file")
        self.assertEqual(call_operation("prs.list_imported_scores")["score_count"], 0)

    def test_catalog_text_labels_enforce_identity_build_and_count(self):
        for declaration in ("# Original Genome Build = GRCh37", "# Number of Variants = 9",
                            "# PGS ID = PGS900117", "# Number of Variants = 2\n#variants_number=1"):
            with self.subTest(declaration=declaration):
                self.assertEqual(self._import(declaration, harmonized=False)["status"], "invalid_scoring_file")
        result = self._import("# Original Genome Build = hg38\n# Number of Variants = 1", harmonized=False)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["source_choice"]["build_evidence"], "genome_build")

    def test_truncated_score_is_rejected_on_import_and_cache_read(self):
        header = "#HmPOS_build=GRCh38"
        self.assertEqual(self._import(header + "\n#variants_number=50")["status"], "invalid_scoring_file")
        imported = self._import(header + "\n#variants_number=1")
        path = Path(imported["score_cache"]["manifest_path"])
        manifest = json.loads(path.read_text())
        manifest["scoring_file_metadata"]["variants_number"] = "50"
        path.write_text(json.dumps(manifest))
        self._select_approved_agi(self._write_indexed_vcf("calls.vcf"))
        blocked = call_operation("prs.check_score_overlap", {"pgs_id": "PGS900116"})
        self.assertEqual(blocked["status"], "requires_score_import")
        self.assertEqual(blocked["score_cache_status"]["validation"]["reason"], "invalid_score_row_count")

    def test_mislabeled_cache_blocks_scoring_and_reference_panel_materialization(self):
        result = self._import("#genome_build=GRCh37\n#HmPOS_build=GRCh38")
        path = Path(result["score_cache"]["manifest_path"])
        manifest = json.loads(path.read_text())
        manifest["scoring_file_metadata"]["hmpos_build"] = "GRCh37"
        path.write_text(json.dumps(manifest))
        self._select_approved_agi(self._write_indexed_vcf("calls.vcf"))
        for operation in ("prs.check_score_overlap", "prs.calculate_score", "prs.import_reference_genotypes"):
            with self.subTest(operation=operation):
                blocked = call_operation(operation, {"pgs_id": "PGS900116"})
                self.assertEqual(blocked["status"], "requires_score_import")
                self.assertEqual(blocked["score_cache_status"]["validation"]["reason"], "coordinate_build_mismatch")
        self.assertEqual(self._import("#HmPOS_build=GRCh38")["status"], "completed")
