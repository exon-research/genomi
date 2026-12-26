"""End-to-end contract tests for local AlphaGenome AVI personal prediction matching, querying, and version updates."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from unittest import mock

import pysam

from genomi.capabilities.variant.effect_prediction import personal_store
from genomi.interfaces.presentation import present_result
from genomi.operations import OperationError, call_operation
from genomi.runtime import context as runtime_context
from genomi.runtime.libraries import manager as library_manager
from genomi.runtime.libraries import registry as library_registry
from genomi.runtime.paths import CLINVAR_MATCHES_NAME

from tests.support.runtime.genomi import GenomiRuntimeTestCase

MATCH_OP = "variant.match_effect_predictions"
QUERY_OP = "variant.query_effect_predictions"
FETCH_OP = "variant.fetch_effect_predictions"
RECORD_OP = "evidence_updates.record_finding_snapshot"
COMPARE_OP = "evidence_updates.compare_finding_snapshot"

_SAMPLE_VCF = """##fileformat=VCFv4.2
##contig=<ID=chr1,length=248956422>
##contig=<ID=chr17,length=83257441>
##contig=<ID=chrM,length=16569>
##FILTER=<ID=PASS,Description="All filters passed">
##FILTER=<ID=LowQual,Description="Low quality">
##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
##FORMAT=<ID=DP,Number=1,Type=Integer,Description="Read Depth">
##FORMAT=<ID=GQ,Number=1,Type=Integer,Description="Genotype Quality">
##FORMAT=<ID=FT,Number=1,Type=String,Description="Sample filter">
#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE1
chr1\t1000\trs1000\tA\tG\t99\tPASS\t.\tGT:DP:GQ\t0/1:35:99
chr1\t1500\trs1500\tC\tT,A\t99\tPASS\t.\tGT:DP:GQ\t0/2:30:90
chr1\t2000\trs2000\tG\tA\t25\tLowQual\t.\tGT:DP:GQ\t0/1:18:45
chr1\t2200\trs2200\tT\tC\t99\tPASS\t.\tGT:DP:GQ:FT\t0/1:25:60:LowCall
chr1\t2500\trs2500\tG\tT\t99\tPASS\t.\tGT:DP:GQ\t0/1:6:15
chr1\t3000\trs3000\tAT\tA\t99\tPASS\t.\tGT:DP:GQ\t0/1:40:99
chr1\t4000\trs4000\tC\tG\t99\tPASS\t.\tGT:DP:GQ\t0/1:32:95
chr17\t10500\trs1701\tG\tA\t99\tPASS\t.\tGT:DP:GQ\t0/1:42:99
chr17\t14000\trs1702\tA\tT\t99\tPASS\t.\tGT:DP:GQ\t0/1:38:92
chr17\t25000\trs1703\tC\tT\t99\tPASS\t.\tGT:DP:GQ\t0/1:40:99
chrM\t500\t.\tA\tG\t99\tPASS\t.\tGT:DP:GQ\t1/1:100:99
"""

_AVI_V1_ROWS = [
    # chr1:1000 A>G high impact (PHRED 26.5), will stay high and shift up in v2
    ("chr1", 1000, "A", "G", 2.15, 26.5),
    # chr1:1500 C>T uncarried decoy (GT is 0/2 -> C>A), must NOT be matched
    ("chr1", 1500, "C", "T", 3.90, 45.0),
    # chr1:1500 C>A carried alt (PHRED 22.0), will drop below 20 in v2
    ("chr1", 1500, "C", "A", 1.75, 22.0),
    # chr1:2000 G>A non-PASS site (PHRED 31.2), matched so pass_only=False can inspect it
    ("chr1", 2000, "G", "A", 2.85, 31.2),
    # chr1:2200 T>C failed FORMAT/FT (PHRED 28.0)
    ("chr1", 2200, "T", "C", 2.40, 28.0),
    # chr1:2500 G>T low depth/GQ (PHRED 24.0)
    ("chr1", 2500, "G", "T", 1.95, 24.0),
    # chr1:4000 reference mismatch in AVI (AVI has T, AGI has C) -> counted as ref mismatch
    ("chr1", 4000, "T", "G", 2.10, 25.0),
    # chr17:10500 inside TESTGENE (PHRED 23.0), unchanged in v2
    ("chr17", 10500, "G", "A", 1.80, 23.0),
    # chr17:14000 2000 bp downstream of TESTGENE (PHRED 18.5 in v1, rises to 25.5 in v2)
    ("chr17", 14000, "A", "T", 1.35, 18.5),
    # chr17:25000 far from TESTGENE (PHRED 21.0 in v1, absent in v2 -> no_longer_covered)
    ("chr17", 25000, "C", "T", 1.60, 21.0),
]

_AVI_V2_ROWS = [
    # Shifted significantly (+5.0 PHRED)
    ("chr1", 1000, "A", "G", 2.95, 31.5),
    ("chr1", 1500, "C", "T", 3.90, 45.0),
    # Dropped below threshold (22.0 -> 16.5), still covered
    ("chr1", 1500, "C", "A", 1.10, 16.5),
    ("chr1", 2000, "G", "A", 2.85, 31.2),
    ("chr1", 2200, "T", "C", 2.40, 28.0),
    ("chr1", 2500, "G", "T", 1.95, 24.0),
    ("chr1", 4000, "T", "G", 2.10, 25.0),
    # Unchanged (< 2.0 PHRED delta)
    ("chr17", 10500, "G", "A", 1.85, 23.4),
    # Newly above threshold (18.5 -> 25.5)
    ("chr17", 14000, "A", "T", 2.12, 25.5),
    # chr17:25000 removed from v2 -> no_longer_covered
]

_MINI_GENCODE_GTF = (
    'chr1\tHAVANA\tgene\t900\t2600\t.\t+\t.\tgene_id "ENSG00000000002.1"; gene_name "FREEGENE"; gene_type "protein_coding";\n'
    'chr17\tHAVANA\tgene\t10000\t12000\t.\t+\t.\tgene_id "ENSG00000000001.1"; gene_name "TESTGENE"; gene_type "protein_coding";\n'
    'chr17\tHAVANA\texon\t10400\t10600\t.\t+\t.\tgene_id "ENSG00000000001.1"; gene_name "TESTGENE"; gene_type "protein_coding";\n'
    'chr17\tHAVANA\tCDS\t10400\t10600\t.\t+\t.\tgene_id "ENSG00000000001.1"; gene_name "TESTGENE"; gene_type "protein_coding";\n'
)

_MINI_ENCODE_CCRE_BED = (
    "chr17\t13950\t14100\tEH38E1234567\t0\t.\t13950\t14100\t255,205,0\tdELS,CTCF-bound\n"
)

_MINI_GNOMAD_CONSTRAINT = (
    "gene\ttranscript\tmane_select\tcanonical\tlof.pLI\tlof.oe_ci.upper\tmis.z_score\n"
    "TESTGENE\tENST00000000001\ttrue\ttrue\t0.999\t0.18\t3.40\n"
    "FREEGENE\tENST00000000002\ttrue\ttrue\t0.01\t1.25\t-0.30\n"
)


def _write_avi_file(path: Path, rows: list[tuple[str, int, str, str, float, float]], *, tabix: bool = True) -> Path:
    tsv_path = path.with_suffix("") if path.suffix == ".gz" else path
    lines = ["#chr\tpos\tref\talt\traw\tphred\n"]
    for chrom, pos, ref, alt, raw, phred in rows:
        lines.append(f"{chrom}\t{pos}\t{ref}\t{alt}\t{raw}\t{phred}\n")
    tsv_path.write_text("".join(lines), encoding="utf-8")
    if tabix:
        gz_path = Path(f"{tsv_path}.gz")
        pysam.tabix_compress(str(tsv_path), str(gz_path), force=True)
        pysam.tabix_index(str(gz_path), seq_col=0, start_col=1, end_col=1, force=True)
        tsv_path.unlink()
        return gz_path
    return tsv_path


class PersonalEffectPredictionTests(GenomiRuntimeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tmp_path = Path(self._home_tmp.name).resolve()
        self.vcf_path = self.tmp_path / "sample.vcf"
        self.vcf_path.write_text(_SAMPLE_VCF, encoding="utf-8")
        call_operation("genomi.parse_source", {"source": str(self.vcf_path)})
        self.agi = runtime_context.active_agi_record()
        self.work_dir = Path(str(self.agi["work_dir"]))

    def install_avi(
        self,
        rows: list[tuple[str, int, str, str, float, float]],
        *,
        version: str,
        name: str = "avi_scores.tsv",
        tabix: bool = True,
        force: bool = True,
    ) -> Path:
        source_file = _write_avi_file(self.tmp_path / name, rows, tabix=tabix)
        res = library_manager.refresh(
            "alphagenome-avi-grch38",
            force=force,
            root=self.genomi_home,
            alphagenome_avi=str(source_file),
            alphagenome_avi_version=version,
        )
        self.assertEqual(res["status"], "completed")
        return source_file

    def install_mini_gencode(self) -> None:
        target = self.genomi_home / "reference" / "gencode" / "gencode.v49.GRCh38.annotation.gtf.gz"
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(target, "wt", encoding="utf-8") as handle:
            handle.write(_MINI_GENCODE_GTF)

    def install_mini_encode_ccre(self) -> None:
        target = self.genomi_home / "reference" / "encode" / "encode-cCREs.V4.GRCh38.bed.gz"
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(target, "wt", encoding="utf-8") as handle:
            handle.write(_MINI_ENCODE_CCRE_BED)

    def install_mini_gnomad_constraint(self) -> None:
        target = self.genomi_home / "resources" / "gnomad" / "gnomad.v4.1.constraint_metrics.tsv"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_MINI_GNOMAD_CONSTRAINT, encoding="utf-8")

    def test_avi_library_is_opt_in_and_excluded_from_default_everything(self) -> None:
        spec = library_registry.get("alphagenome-avi-grch38")
        self.assertTrue(spec.manual_source_required)
        self.assertNotIn("alphagenome-avi-grch38", library_registry.default_everything())
        status = library_manager.status("alphagenome-avi-grch38", root=self.genomi_home)
        self.assertFalse(status["installed"])
        self.assertIn("--alphagenome-avi", status["install_command"])

        missing = library_manager.refresh("alphagenome-avi-grch38", root=self.genomi_home)
        self.assertEqual(missing["status"], "manual_source_required")

    def test_missing_library_blocks_match_and_query_cleanly(self) -> None:
        for op in (MATCH_OP, QUERY_OP):
            res = call_operation(op, {})
            self.assertEqual(res["status"], "requires_library_install")
            self.assertEqual(res["missing_library"]["library"], "alphagenome-avi-grch38")
            self.assertEqual(res["evidence_envelope"]["finding_state"], "blocked_missing_library")

    def test_tabix_match_audits_alleles_and_survives_public_file_removal(self) -> None:
        avi_source = self.install_avi(_AVI_V1_ROWS, version="avi-2026.09")

        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network call")):
            matched = call_operation(MATCH_OP, {})

        self.assertEqual(matched["status"], "completed")
        self.assertEqual(matched["materialization_state"], "completed")
        self.assertEqual(matched["library_version"], "avi-2026.09")
        self.assertTrue(matched["model"]["evidence_dependencies"]["composite_model"])
        self.assertIn("alphamissense", matched["model"]["evidence_dependencies"]["incorporates_inputs"])
        self.assertIn(
            "gnomad_v4.1_allele_frequency",
            matched["model"]["evidence_dependencies"]["training_label_sources"],
        )

        audit = matched["coverage_audit"]
        self.assertEqual(audit["observed_snv_alleles"], 9)
        self.assertEqual(audit["matched_snv_alleles"], 8)
        self.assertEqual(audit["reference_mismatch_alleles"], 1)  # chr1:4000 C vs T
        self.assertEqual(audit["out_of_scope_non_snv_alleles"], 1)  # chr1:3000 AT>A
        self.assertEqual(audit["out_of_scope_contig_alleles"], 1)  # chrM:500

        # Idempotent reuse without re-scanning.
        second = call_operation(MATCH_OP, {})
        self.assertEqual(second["materialization_state"], "already_current")

        # Remove the installed public AVI source file and confirm personal predictions stay queryable offline!
        installed_avi = self.genomi_home / "resources" / "alphagenome" / "GRCh38" / "avi_scores.tsv.gz"
        installed_avi.unlink()
        avi_source.unlink()

        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network call")):
            queried = call_operation(QUERY_OP, {"min_phred": 20.0})

        self.assertEqual(queried["status"], "completed")
        self.assertEqual(queried["snapshot_binding"], "exact_snapshot_matched")
        # Only passing calls with depth >= 10, gq >= 20, phred >= 20:
        # chr1:1000 (26.5), chr17:10500 (23.0), chr1:1500 C>A (22.0), chr17:25000 (21.0)
        # Excludes: chr1:1500 C>T (uncarried), chr1:2000 (LowQual), chr1:2200 (FT=LowCall), chr1:2500 (DP=6,GQ=15)
        coords = [(v["chrom"], v["pos"], v["ref"], v["alt"]) for v in queried["variants"]]
        self.assertEqual(
            coords,
            [
                ("chr1", 1000, "A", "G"),
                ("chr17", 10500, "G", "A"),
                ("chr1", 1500, "C", "A"),
                ("chr17", 25000, "C", "T"),
            ],
        )

        # Lowering filters in a follow-up query needs NO re-scan of the public file!
        relaxed = call_operation(
            QUERY_OP,
            {"min_phred": 20.0, "pass_only": False, "min_depth": 5, "min_genotype_quality": 10},
        )
        relaxed_coords = [(v["chrom"], v["pos"], v["ref"], v["alt"]) for v in relaxed["variants"]]
        self.assertIn(("chr1", 2000, "G", "A"), relaxed_coords)
        self.assertIn(("chr1", 2200, "T", "C"), relaxed_coords)
        self.assertIn(("chr1", 2500, "G", "T"), relaxed_coords)
        self.assertNotIn(("chr1", 1500, "C", "T"), relaxed_coords)

        # Presentation round-trip stays clean.
        presented = present_result(QUERY_OP, queried)
        self.assertEqual(presented["status"], "completed")

    def test_streaming_unindexed_tsv_and_chromosome_resume(self) -> None:
        self.install_avi(_AVI_V1_ROWS, version="avi-plain", name="avi_plain.tsv", tabix=False)
        res = call_operation(MATCH_OP, {})
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["coverage_audit"]["matched_snv_alleles"], 8)

        # Simulate an interrupted run where chr1 finished and chr17 is pending.
        self.install_avi(_AVI_V1_ROWS, version="avi-tabix-resume", name="avi_resume.tsv", tabix=True)
        store_file = personal_store.store_path(self.work_dir, "alphagenome_avi")
        # Run fresh once to get exact source fingerprint, then rewind metadata to simulate crash after chr1.
        first = call_operation(MATCH_OP, {"force": True})
        self.assertEqual(first["materialization_state"], "completed")
        with personal_store.open_writable(store_file) as conn:
            conn.execute("delete from allele_predictions where chrom_code = ?", (personal_store.CHROM_TO_CODE["chr17"],))
            personal_store.write_metadata(
                conn,
                {
                    "materialization_status": "in_progress",
                    "completed_chromosomes": ["chr1"],
                },
            )
            conn.commit()

        resumed = call_operation(MATCH_OP, {})
        self.assertEqual(resumed["materialization_state"], "resumed_and_completed")
        self.assertEqual(resumed["coverage_audit"]["matched_snv_alleles"], 8)

    def test_gene_flank_semantics_and_offline_clinvar_cross_reference(self) -> None:
        self.install_avi(_AVI_V1_ROWS, version="avi-2026.09")
        self.install_mini_gencode()
        call_operation(MATCH_OP, {})

        # Gene body only (gene_flank_bp=0) hits chr17:10500, not chr17:14000.
        body = call_operation(QUERY_OP, {"genes": ["TESTGENE"], "min_phred": 15.0})
        self.assertEqual([(v["chrom"], v["pos"]) for v in body["variants"]], [("chr17", 10500)])
        assoc = body["variants"][0]["gene_associations"][0]
        self.assertEqual(assoc["match_basis"], "gencode_gene_interval_overlap")
        self.assertEqual(assoc["distance_bp"], 0)
        self.assertFalse(assoc["regulatory_target_established"])

        # Flanking window (gene_flank_bp=3000) includes chr17:14000 with explicit flanking basis.
        flanked = call_operation(QUERY_OP, {"genes": ["TESTGENE"], "gene_flank_bp": 3000, "min_phred": 15.0})
        self.assertEqual([(v["chrom"], v["pos"]) for v in flanked["variants"]], [("chr17", 10500), ("chr17", 14000)])
        flank_assoc = flanked["variants"][1]["gene_associations"][0]
        self.assertEqual(flank_assoc["match_basis"], "gencode_gene_flanking_window")
        self.assertEqual(flank_assoc["distance_bp"], 2000)
        self.assertFalse(flank_assoc["regulatory_target_established"])

        # ClinVar filter refuses cleanly before ClinVar matches exist.
        unready = call_operation(QUERY_OP, {"clinvar_filter": "unclassified_only"})
        self.assertEqual(unready["status"], "not_materialized")
        self.assertEqual(unready["reason"], "clinvar_matches_required_for_clinvar_filter")

        # Publish through the same release and snapshot binding used for real queries.
        target = self.genomi_home / "resources" / "clinvar" / "GRCh38" / "clinvar.vcf.gz"
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(target, "wt", encoding="utf-8") as handle:
            handle.write(
                "##fileformat=VCFv4.2\n##fileDate=20260901\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
                "1\t1000\t1001\tA\tG\t.\t.\tALLELEID=1001;CLNSIG=Uncertain_significance;GENEINFO=GENE1:1\n"
                "17\t10500\t1002\tG\tA\t.\t.\tALLELEID=1002;CLNSIG=Pathogenic;GENEINFO=TESTGENE:2\n"
            )
        call_operation("clinvar.match_variants", {})
        unclassified = call_operation(QUERY_OP, {"min_phred": 20.0, "clinvar_filter": "unclassified_only"})
        self.assertEqual(
            [(v["chrom"], v["pos"]) for v in unclassified["variants"]],
            [("chr1", 1500), ("chr17", 25000)],
        )

        vus = call_operation(QUERY_OP, {"min_phred": 20.0, "clinvar_filter": "vus_or_conflicting"})
        self.assertEqual([(v["chrom"], v["pos"]) for v in vus["variants"]], [("chr1", 1000)])
        self.assertEqual(vus["variants"][0]["clinvar"]["clinvar_id"], "1001")

        matches = self.work_dir / CLINVAR_MATCHES_NAME
        matches.write_text("", encoding="utf-8")
        blocked = call_operation(QUERY_OP, {"clinvar_filter": "unclassified_only"})
        self.assertEqual(blocked["reason"], "clinvar_matches_required_for_clinvar_filter")

    def test_prediction_filter_retains_distinct_classifications_of_one_allele(self) -> None:
        self.install_avi(_AVI_V1_ROWS, version="avi-v1")
        call_operation(MATCH_OP, {})
        target = self.genomi_home / "resources" / "clinvar" / "GRCh38" / "clinvar.vcf.gz"
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(target, "wt", encoding="utf-8") as handle:
            handle.write(
                "##fileformat=VCFv4.2\n##fileDate=20260901\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
                "1\t1000\t1001\tA\tG\t.\t.\tALLELEID=1001;CLNSIG=Uncertain_significance\n"
                "1\t1000\t1002\tA\tG\t.\t.\tALLELEID=1002;CLNSIG=Benign\n"
            )
        call_operation("clinvar.match_variants", {})
        result = call_operation(QUERY_OP, {"clinvar_filter": "vus_or_conflicting"})
        self.assertEqual(result["returned_variant_count"], 1)
        records = result["variants"][0]["clinvar"]["records"]
        self.assertCountEqual(
            [(row["clinvar_id"], row["clinical_significance"]) for row in records],
            [("1001", "Uncertain_significance"), ("1002", "Benign")],
        )

    def test_pagination_and_cursor_validation(self) -> None:
        self.install_avi(_AVI_V1_ROWS, version="avi-2026.09")
        call_operation(MATCH_OP, {})

        page1 = call_operation(QUERY_OP, {"min_phred": 20.0, "limit": 2})
        self.assertEqual(len(page1["variants"]), 2)
        self.assertTrue(page1["truncated"])
        self.assertIn("next_cursor", page1)

        page2 = call_operation(QUERY_OP, {"min_phred": 20.0, "limit": 2, "cursor": page1["next_cursor"]})
        self.assertEqual(len(page2["variants"]), 2)
        self.assertFalse(page2["truncated"])
        all_pos = [v["pos"] for v in page1["variants"] + page2["variants"]]
        self.assertEqual(all_pos, [1000, 10500, 1500, 25000])

        # Cursor bound to different query parameters is rejected.
        with self.assertRaises(OperationError):
            call_operation(QUERY_OP, {"min_phred": 15.0, "limit": 2, "cursor": page1["next_cursor"]})

    def test_grch37_genome_is_out_of_scope_for_grch38_avi(self) -> None:
        self.install_avi(_AVI_V1_ROWS, version="avi-2026.09")
        res = call_operation(MATCH_OP, {"genome_build": "GRCh37"})
        self.assertEqual(res["status"], "out_of_scope_for_input")
        self.assertEqual(res["reason"], "genome_build_outside_model_scope")

    def test_revoked_access_blocks_personal_predictions(self) -> None:
        self.install_avi(_AVI_V1_ROWS, version="avi-2026.09")
        call_operation("active_genome_index.revoke_access", {})
        with self.assertRaises(OperationError):
            call_operation(MATCH_OP, {})
        with self.assertRaises(OperationError):
            call_operation(QUERY_OP, {})

    def test_fetch_effect_predictions_enriches_non_coding_snv_from_local_avi(self) -> None:
        self.install_avi(_AVI_V1_ROWS, version="avi-2026.09")
        vep_response = [
            {
                "input": "17 14000 . A T . . .",
                "seq_region_name": "17",
                "start": 14000,
                "end": 14000,
                "allele_string": "A/T",
                "variant_class": "SNV",
                "most_severe_consequence": "downstream_gene_variant",
                "transcript_consequences": [
                    {
                        "gene_symbol": "TESTGENE",
                        "gene_id": "ENSG00000000001",
                        "transcript_id": "ENST00000000001",
                        "variant_allele": "T",
                        "consequence_terms": ["downstream_gene_variant"],
                        "canonical": 1,
                    }
                ],
            }
        ]
        with (
            mock.patch(
                "genomi.capabilities.variant.effect_prediction.ensembl_vep.post_json",
                side_effect=[
                    [{"query": "17:14000..14000:1", "seq": "A"}],
                    vep_response,
                ],
            ),
            mock.patch(
                "genomi.capabilities.variant.effect_prediction.ensembl_vep.fetch_json",
                return_value={"releases": [116]},
            ),
        ):
            res = call_operation(
                FETCH_OP,
                {"variants": [{"chrom": "17", "pos": 14000, "ref": "A", "alt": "T"}], "genome_build": "GRCh38"},
            )

        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["coverage_state"], "data_returned")
        pred = res["variant_predictions"][0]["predictions"]
        self.assertEqual(pred["alphamissense"]["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(pred["loftee"]["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(pred["alphagenome_avi"]["coverage_state"], "data_returned")
        self.assertEqual(pred["alphagenome_avi"]["phred"], 18.5)
        self.assertIn(
            "composite_prediction_model:do_not_double_count_dependent_sources",
            res["evidence_envelope"]["guidance"],
        )

    def test_evidence_updates_tracks_alphagenome_avi_across_releases(self) -> None:
        self.install_avi(_AVI_V1_ROWS, version="avi-2026.09", name="avi_v1.tsv")
        call_operation(MATCH_OP, {})

        # Record baseline on v1.
        recorded = call_operation(RECORD_OP, {"source": "alphagenome_avi"})
        self.assertEqual(recorded["status"], "completed")
        self.assertEqual(recorded["snapshot_state"], "snapshot_recorded")
        self.assertEqual(recorded["finding_snapshot"]["library"], "alphagenome-avi-grch38")
        self.assertEqual(recorded["finding_snapshot"]["library_version"], "avi-2026.09")
        # 7 alleles in v1 have PHRED >= 20 (all matched except chr17:14000 at 18.5).
        self.assertEqual(recorded["finding_snapshot"]["finding_count"], 7)

        # Recording again on same release is idempotent.
        again = call_operation(RECORD_OP, {"source": "alphagenome_avi"})
        self.assertEqual(again["snapshot_state"], "snapshot_already_recorded")

        # Comparing before updating reports library_unchanged_since_snapshot.
        unchanged_cmp = call_operation(COMPARE_OP, {"source": "alphagenome_avi"})
        self.assertEqual(unchanged_cmp["comparison_state"], "library_unchanged_since_snapshot")

        # Update library to v2 and re-match personal predictions.
        self.install_avi(_AVI_V2_ROWS, version="avi-2026.12", name="avi_v2.tsv", force=True)
        rematched = call_operation(MATCH_OP, {})
        self.assertEqual(rematched["materialization_state"], "completed")

        compared = call_operation(COMPARE_OP, {"source": "alphagenome_avi"})
        self.assertEqual(compared["status"], "completed")
        self.assertEqual(compared["comparison_state"], "changes_found")
        self.assertEqual(compared["earlier_snapshot"]["library_version"], "avi-2026.09")
        self.assertEqual(compared["current_reading"]["library_version"], "avi-2026.12")
        self.assertEqual(
            compared["change_counts"],
            {
                "newly_above_threshold": 1,   # chr17:14000 (18.5 -> 25.5)
                "score_changed": 1,            # chr1:1000 (26.5 -> 31.5)
                "dropped_below_threshold": 1,  # chr1:1500 C>A (22.0 -> 16.5, still covered!)
                "no_longer_covered": 1,        # chr17:25000 (absent in v2)
                "unchanged": 4,                # chr1:2000, chr1:2200, chr1:2500, chr17:10500
            },
        )
        # Verify dropped_below_threshold carries exact lowered score, separate from no_longer_covered.
        dropped = compared["dropped_below_threshold"][0]
        self.assertEqual((dropped["chrom"], dropped["pos"]), ("chr1", 1500))
        self.assertEqual(dropped["from"]["phred"], 22.0)
        self.assertEqual(dropped["to"]["phred"], 16.5)
        self.assertEqual(dropped["support_status"], "supported")

        lost = compared["no_longer_covered"][0]
        self.assertEqual((lost["chrom"], lost["pos"]), ("chr17", 25000))
        self.assertNotIn("to", lost)

        shifted = compared["score_changed"][0]
        self.assertEqual((shifted["chrom"], shifted["pos"]), ("chr1", 1000))
        self.assertEqual(shifted["phred_delta"], 5.0)
        self.assertEqual(shifted["support_status"], "supported")

        # Calibration summary compares whole-genome counts across releases.
        cal = compared["calibration_summary"]
        self.assertEqual(cal["earlier"]["matched_count"], 8)
        self.assertEqual(cal["current"]["matched_count"], 7)
        self.assertTrue(cal["global_distribution_shifted"])
        self.assertIn(
            "prediction_calibration_shifted:distinguish_global_rank_shift_from_variant_reassessment",
            compared["evidence_envelope"]["guidance"],
        )

    def test_portable_origin_snapshot_binding_verification(self) -> None:
        meta = {
            "agi_snapshot_id": "agi-snapshot-sha256-aaa",
            "agi_origin_snapshot_id": None,
        }
        self.assertEqual(
            personal_store.verify_store_binding(
                meta,
                agi_snapshot_id="agi-snapshot-sha256-bbb",
                agi_origin_snapshot_id="agi-snapshot-sha256-aaa",
            ),
            "origin_snapshot_matched",
        )
        self.assertEqual(
            personal_store.verify_store_binding(
                meta,
                agi_snapshot_id="agi-snapshot-sha256-ccc",
                agi_origin_snapshot_id="agi-snapshot-sha256-ddd",
            ),
            "snapshot_mismatch",
        )

    def test_composable_offline_discovery_filters_and_local_context_enrichment(self) -> None:
        from genomi.evidence import init_evidence_db
        from genomi.evidence.store.connection import connect_evidence

        self.install_avi(_AVI_V1_ROWS, version="avi-2026.09")
        call_operation(MATCH_OP, {})

        # Missing required libraries fail explicitly rather than silently skipping filters.
        missing_loeuf = call_operation(QUERY_OP, {"min_phred": 15.0, "max_gene_loeuf": 0.35})
        self.assertEqual(missing_loeuf["status"], "requires_library_install")
        self.assertEqual(missing_loeuf["missing_library"]["library"], "gnomad-gene-constraint")

        missing_reg = call_operation(QUERY_OP, {"min_phred": 15.0, "regulatory_only": True})
        self.assertEqual(missing_reg["status"], "requires_library_install")
        self.assertEqual(missing_reg["missing_library"]["library"], "encode-ccre-grch38")

        # Install all three local offline annotation libraries + one local population frequency record.
        self.install_mini_gencode()
        self.install_mini_encode_ccre()
        self.install_mini_gnomad_constraint()
        evidence_db = Path(str(self.agi["evidence_db"]))
        init_evidence_db(evidence_db)
        with connect_evidence(evidence_db, attach_shared=False) as conn:
            conn.execute(
                """
                insert into population_frequencies(
                    chrom, pos, ref, alt, genome_build, source, population,
                    allele_frequency, allele_count, allele_number, raw_info_json, source_path, imported_at
                ) values ('chr1', 1500, 'C', 'A', 'GRCh38', 'local_1000g', 'global', 0.05, 250, 5000, '{}', 'local.vcf', '2026-09-01T00:00:00Z')
                """
            )
            conn.commit()

        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network call")):
            # 1) Full local context enrichment on returned page (coding_exon, intronic, intergenic, dELS, LOEUF, AF).
            enriched = call_operation(QUERY_OP, {"min_phred": 15.0})
            self.assertEqual(
                enriched["local_context_sources"],
                {
                    "gencode": "attached",
                    "encode_ccre": "attached",
                    "gnomad_gene_constraint": "attached",
                    "local_population_frequencies": "attached",
                },
            )
            by_pos = {(v["chrom"], v["pos"]): v for v in enriched["variants"]}
            # chr17:10500 is in TESTGENE CDS with LOEUF=0.18
            v_coding = by_pos[("chr17", 10500)]
            self.assertEqual(v_coding["overlapping_genes"][0]["symbol"], "TESTGENE")
            self.assertEqual(v_coding["overlapping_genes"][0]["region_class"], "coding_exon")
            self.assertEqual(v_coding["gene_constraint"]["TESTGENE"]["loeuf"], 0.18)
            # chr17:14000 is intergenic AND hits ENCODE dELS enhancer!
            v_enhancer = by_pos[("chr17", 14000)]
            self.assertEqual(v_enhancer["genomic_location_class"], "intergenic")
            self.assertEqual(v_enhancer["regulatory_elements"][0]["ccre_class"], "dELS,CTCF-bound")
            # chr1:1500 has local AF=0.05 attached
            self.assertEqual(by_pos[("chr1", 1500)]["population_frequency"]["max_allele_frequency"], 0.05)

            # 2) Filter to constrained genes only (LOEUF <= 0.35 -> TESTGENE only, excludes FREEGENE LOEUF=1.25).
            constrained = call_operation(QUERY_OP, {"min_phred": 15.0, "max_gene_loeuf": 0.35})
            self.assertEqual([(v["chrom"], v["pos"]) for v in constrained["variants"]], [("chr17", 10500)])
            self.assertEqual(constrained["constrained_gene_count"], 1)

            # 3) Constrained genes + 3kb flanking window catches the TESTGENE-flanking enhancer variant too!
            constrained_flank = call_operation(
                QUERY_OP, {"min_phred": 15.0, "max_gene_loeuf": 0.35, "gene_flank_bp": 3000}
            )
            self.assertEqual(
                [(v["chrom"], v["pos"]) for v in constrained_flank["variants"]],
                [("chr17", 10500), ("chr17", 14000)],
            )

            # 4) Filter to ENCODE regulatory elements only -> chr17:14000 dELS!
            reg_only = call_operation(QUERY_OP, {"min_phred": 15.0, "regulatory_only": True})
            self.assertEqual([(v["chrom"], v["pos"]) for v in reg_only["variants"]], [("chr17", 14000)])

            # 5) Local population frequency filter excludes common chr1:1500 (AF=0.05) while preserving unreported alleles!
            rare_only = call_operation(QUERY_OP, {"min_phred": 20.0, "max_population_frequency": 0.01})
            self.assertNotIn(("chr1", 1500), [(v["chrom"], v["pos"]) for v in rare_only["variants"]])
            self.assertEqual(rare_only["evidence_envelope"]["observations"]["excluded_above_population_frequency_count"], 1)
            self.assertEqual(rare_only["variants"][0]["population_frequency"]["state"], "frequency_not_reported")
            self.assertIn(
                "population_frequency_not_reported:fetch_population_frequency_before_calling_row_rare",
                rare_only["evidence_envelope"]["guidance"],
            )

    def test_parallel_workers_tabix_matching_produces_identical_results(self) -> None:
        self.install_avi(_AVI_V1_ROWS, version="avi-parallel")
        res = call_operation(MATCH_OP, {"parallel_workers": 2, "force": True})
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["coverage_audit"]["matched_snv_alleles"], 8)
        self.assertEqual(res["coverage_audit"]["reference_mismatch_alleles"], 1)

    def test_rare_variants_triage_connects_installed_local_avi_predictor(self) -> None:
        # Install ClinVar covering chr1:1000 and chr17:10500 (same tier, missense VUS),
        # plus local AVI where chr1:1000 scores PHRED 26.5 (damaging) and chr17:10500 scores 14.0 (tolerated).
        clinvar_path = self.genomi_home / "resources" / "clinvar" / "GRCh38" / "clinvar.vcf.gz"
        clinvar_path.parent.mkdir(parents=True, exist_ok=True)
        clinvar_text = (
            "##fileformat=VCFv4.2\n"
            "##fileDate=2026-01-01\n"
            "##source=ClinVar\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
            "1\t1000\t101\tA\tG\t.\t.\tALLELEID=101;CLNSIG=Uncertain_significance;CLNREVSTAT=criteria_provided,_single_submitter;CLNDN=CondA;GENEINFO=GENEA:1;MC=SO:0001583|missense_variant;AF_EXAC=0.0005\n"
            "17\t10500\t102\tG\tA\t.\t.\tALLELEID=102;CLNSIG=Uncertain_significance;CLNREVSTAT=criteria_provided,_single_submitter;CLNDN=CondB;GENEINFO=GENEB:2;MC=SO:0001583|missense_variant;AF_EXAC=0.0001\n"
        )
        with gzip.open(clinvar_path, "wt", encoding="utf-8") as handle:
            handle.write(clinvar_text)

        self.install_avi(
            [
                ("chr1", 1000, "A", "G", 2.15, 26.5),
                ("chr17", 10500, "G", "A", 0.50, 14.0),
            ],
            version="avi-triage",
            name="avi_triage.tsv",
        )
        triage = call_operation("rare_variants.triage_candidates", {})
        self.assertEqual(triage["status"], "completed")
        # chr1:1000 is less rare than chr17:10500 (0.0005 vs 0.0001) yet ranks first because AVI classifies it damaging!
        self.assertEqual([row["row_id"] for row in triage["candidates"]], ["chr1-1000-A-G", "chr17-10500-G-A"])
        top_pred = triage["candidates"][0]["predicted_effect"]
        self.assertEqual(top_pred["predictor"], "alphagenome_avi")
        self.assertEqual(top_pred["predicted_class"], "damaging")
        self.assertEqual(top_pred["phred"], 26.5)
        self.assertTrue(top_pred["composite_model"])
        self.assertIn(
            "composite_prediction_model:do_not_double_count_dependent_sources",
            triage["evidence_envelope"]["guidance"],
        )
        self.assertIn("alphagenome_avi", triage["evidence_envelope"]["coverage"]["consulted_sources"])

    def test_sort_by_agi_summary_inventory_and_packed_ipc_sharding(self) -> None:
        from genomi.capabilities.variant.effect_prediction import personal_materialize

        # 1) Packed 64-bit IPC codec round-trips exact alleles cleanly.
        sample_alleles = {(1000, "A", "G"), (1500, "C", "A"), (250000000, "T", "G")}
        packed = personal_store.pack_alleles_ipc(sample_alleles)
        self.assertEqual(len(packed), 3 * 8)
        self.assertEqual(personal_store.unpack_alleles_ipc(packed), sample_alleles)

        # 2) Sub-chromosome sharding splits wide dense chromosomes cleanly.
        with mock.patch.object(personal_materialize, "_SHARD_MIN_ALLELES", 2):
            fake_obs = {
                (1_000, "A", "G"): object(),
                (60_000_000, "C", "T"): object(),
                (130_000_000, "G", "A"): object(),
            }
            shards = personal_materialize._shard_chromosome_alleles("chr1", fake_obs, enable_sharding=True)  # type: ignore[arg-type]
        self.assertEqual(len(shards), 3)
        reconstructed = set().union(*(personal_store.unpack_alleles_ipc(s[1]) for s in shards))
        self.assertEqual(reconstructed, set(fake_obs))

        # 3) Match, verify active_genome_index.summarize exposes personal_predictions inventory.
        self.install_avi(_AVI_V1_ROWS, version="avi-usability")
        call_operation(MATCH_OP, {"parallel_workers": 2})

        summary = call_operation("active_genome_index.summarize", {})
        self.assertIn("personal_predictions", summary)
        avi_inv = summary["personal_predictions"]["alphagenome_avi"]
        self.assertEqual(avi_inv["status"], "completed")
        self.assertEqual(avi_inv["binding"], "exact_snapshot_matched")
        self.assertEqual(avi_inv["matched_count"], 8)
        self.assertEqual(avi_inv["count_phred_ge_20"], 7)

        # 4) sort_by="position" orders by genomic coordinate; optional_enrichment_libraries lists uninstalled local libs.
        by_pos = call_operation(QUERY_OP, {"min_phred": 20.0, "sort_by": "position"})
        self.assertEqual(
            [(v["chrom"], v["pos"]) for v in by_pos["variants"]],
            [("chr1", 1000), ("chr1", 1500), ("chr17", 10500), ("chr17", 25000)],
        )
        self.assertIn("gencode-grch38", by_pos["optional_enrichment_libraries"])
        self.assertIn("encode-ccre-grch38", by_pos["optional_enrichment_libraries"])
        self.assertIn("gnomad-gene-constraint", by_pos["optional_enrichment_libraries"])

        # 5) Self-healing next_action when all high-PHRED calls lack DP/GQ.
        no_qual_vcf = self.tmp_path / "no_qual.vcf"
        no_qual_vcf.write_text(
            "##fileformat=VCFv4.2\n"
            "##contig=<ID=chr1,length=248956422>\n"
            "##FORMAT=<ID=GT,Number=1,Type=String,Description=\"Genotype\">\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS1\n"
            "chr1\t1000\trs1000\tA\tG\t99\tPASS\t.\tGT\t0/1\n",
            encoding="utf-8",
        )
        call_operation("genomi.parse_source", {"source": str(no_qual_vcf)})
        call_operation(MATCH_OP, {})
        strict_q = call_operation(QUERY_OP, {"min_phred": 20.0})
        self.assertEqual(strict_q["returned_variant_count"], 0)
        actions = strict_q["evidence_envelope"]["next_actions"]
        self.assertTrue(
            any(a.get("action") == "retry_including_calls_without_dp_or_gq" for a in actions)
        )
        recovered = call_operation(QUERY_OP, {"min_phred": 20.0, "include_unreported_quality": True})
        self.assertEqual(recovered["returned_variant_count"], 1)

    def test_variant_resolve_and_gather_allele_context_surface_personal_avi_predictions(self) -> None:
        from genomi.evidence import init_evidence_db

        self.install_avi(_AVI_V1_ROWS, version="avi-2026.09")
        call_operation(MATCH_OP, {})
        evidence_db = Path(str(self.agi["evidence_db"]))
        init_evidence_db(evidence_db)

        # Remove public AVI file to confirm single-variant lookups stay 100% offline from personal store.
        (self.genomi_home / "resources" / "alphagenome" / "GRCh38" / "avi_scores.tsv.gz").unlink()

        resolved = call_operation("variant.resolve", {"chrom": "chr1", "pos": 1000, "ref": "A", "alt": "G"})
        self.assertIn("personal_effect_predictions", resolved)
        personal_entry = resolved["personal_effect_predictions"][0]
        self.assertEqual(personal_entry["model"], "alphagenome_avi")
        self.assertEqual(personal_entry["records"][0]["phred"], 26.5)
        self.assertIn("alphagenome_avi", resolved["evidence_envelope"]["coverage"]["consulted_sources"])
        self.assertIn(
            "composite_prediction_model:do_not_double_count_dependent_sources",
            resolved["evidence_envelope"]["guidance"],
        )

        # Also works when resolving by rsID!
        resolved_rsid = call_operation("variant.resolve", {"rsid": "rs1000"})
        self.assertIn("personal_effect_predictions", resolved_rsid)
        self.assertEqual(resolved_rsid["personal_effect_predictions"][0]["records"][0]["phred"], 26.5)

        # variant.gather_allele_context attaches personal_effect_prediction automatically.
        init_evidence_db(Path(str(self.agi["evidence_db"])))
        gathered = call_operation(
            "variant.gather_allele_context",
            {"chrom": "chr1", "pos": 1000, "ref": "A", "alt": "G"},
        )
        self.assertIn("personal_effect_prediction", gathered)
        self.assertEqual(gathered["personal_effect_prediction"]["phred"], 26.5)
        self.assertEqual(gathered["personal_effect_prediction"]["model"], "alphagenome_avi")

    def test_prediction_evidence_and_followups_stay_with_the_requesting_profile(self) -> None:
        from genomi.evidence import init_evidence_db

        self.install_avi(_AVI_V1_ROWS, version="avi-v1")
        call_operation(MATCH_OP, {})
        init_evidence_db(Path(self.agi["evidence_db"]))
        gather = "variant.gather_allele_context"
        allele = {"chrom": "chr1", "pos": 1000, "ref": "A", "alt": "G"}
        public = call_operation(gather, {**allele, "include_active_genome_index": False})
        self.assertEqual(public["private_sample_context"]["genotype_support"]["count"], 0)
        self.assertIsNone(public.get("personal_effect_prediction"))
        recorded = call_operation(RECORD_OP, {"source": "alphagenome_avi"})
        followup = recorded["evidence_envelope"]["next_actions"][0]
        self.assertEqual(followup["params"]["finding_snapshot_id"], recorded["finding_snapshot"]["finding_snapshot_id"])

        other = self.tmp_path / "second.vcf"
        other.write_text(_SAMPLE_VCF.replace("SAMPLE1", "SAMPLE2").replace("0/1:35:99", "1/1:49:99"))
        call_operation("genomi.parse_source", {"source": str(other)})
        call_operation(MATCH_OP, {})
        selected = runtime_context.active_agi_record()
        self.assertNotEqual(self.agi["agi_id"], selected["agi_id"])
        init_evidence_db(Path(selected["evidence_db"]))
        for profile, depth in ((selected, 49), (self.agi, 35)):
            result = call_operation(gather, {**allele, "agi_id": profile["agi_id"]})
            self.assertEqual(result["personal_effect_prediction"]["observation"]["depth"], depth)
        compared = call_operation(followup["operation"], followup["params"])
        self.assertEqual(compared["comparison_state"], "library_unchanged_since_snapshot")
        materialize = compared["evidence_envelope"]["next_actions"][0]
        self.assertEqual(materialize["params"]["agi_id"], self.agi["agi_id"])

    def test_background_job_progress_reporting_during_matching(self) -> None:
        from genomi.runtime import background_jobs

        self.install_avi(_AVI_V1_ROWS, version="avi-progress")
        job_dir = self.genomi_home / "jobs"
        job_dir.mkdir(parents=True, exist_ok=True)
        job_path = job_dir / "job-progress-test.json"
        background_jobs.write_job(
            job_path,
            {
                "job_id": "job-progress-test",
                "operation": MATCH_OP,
                "status": "running",
                "created_at": "2026-09-01T00:00:00Z",
                "started_at": "2026-09-01T00:00:00Z",
                "updated_at": "2026-09-01T00:00:00Z",
            },
        )
        with background_jobs.bind_active_job(job_path):
            call_operation(MATCH_OP, {"parallel_workers": 2})

        job_state = json.loads(job_path.read_text(encoding="utf-8"))
        self.assertIn("progress", job_state)
        self.assertEqual(job_state["progress"]["phase"], "matching_chromosomes")
        self.assertEqual(job_state["progress"]["completed_chromosomes"], 2)
        self.assertEqual(job_state["progress"]["total_chromosomes"], 2)
        self.assertEqual(job_state["progress"]["percent_complete"], 100.0)

        public = background_jobs.public_job_status(job_state)
        self.assertEqual(public["progress"]["percent_complete"], 100.0)

    def test_portable_backup_and_encrypted_transfer_carry_personal_predictions_and_snapshots(self) -> None:
        import os

        self.install_avi(_AVI_V1_ROWS, version="avi-2026.09")
        call_operation(MATCH_OP, {})
        call_operation(RECORD_OP, {"source": "alphagenome_avi"})
        snapshot_id = self.agi["agi_snapshot_id"]

        # 1) Local backup with personal evidence bundle.
        backup_path = self.tmp_path / "personal.agi"
        exported = call_operation(
            "active_genome_index.export_backup",
            {
                "agi_snapshot_id": snapshot_id,
                "destination": str(backup_path),
                "include_personal_evidence": True,
                "confirmed_by_user": True,
            },
        )
        self.assertEqual(exported["carried_prediction_models"], ["alphagenome_avi"])
        self.assertTrue(exported["carried_finding_snapshots"])
        bundle_path = backup_path.with_name(exported["evidence_bundle_file_name"])
        self.assertTrue(bundle_path.is_file())

        # Restore onto a clean Device 2 (no public AVI installed!).
        device2_home = self.tmp_path / "device2-home"
        with mock.patch.dict(os.environ, {"GENOMI_HOME": str(device2_home), "GENOMI_SESSION_ID": "device2-session"}):
            restored = call_operation(
                "active_genome_index.restore_backup",
                {
                    "backup": str(backup_path),
                    "sha256": exported["sha256"],
                    "evidence_bundle": str(bundle_path),
                    "evidence_bundle_sha256": exported["evidence_bundle_sha256"],
                    "user_nickname": "Device2User",
                    "confirmed_by_user": True,
                },
            )
            self.assertEqual(restored["restored_prediction_models"], ["alphagenome_avi"])
            self.assertTrue(restored["restored_finding_snapshots"])

            # Immediately queryable offline on Device 2 without public AVI library!
            queried = call_operation(QUERY_OP, {"min_phred": 20.0})
            self.assertEqual(queried["status"], "completed")
            self.assertEqual(queried["snapshot_binding"], "origin_snapshot_matched")
            self.assertEqual(len(queried["variants"]), 4)

            # And variant.resolve automatically sees the restored personal AVI predictions!
            resolved = call_operation("variant.resolve", {"chrom": "chr1", "pos": 1000, "ref": "A", "alt": "G"})
            self.assertEqual(resolved["personal_effect_predictions"][0]["records"][0]["phred"], 26.5)

        # 2) Encrypted transfer (.agi.age + .evidence.age) to clean Device 3!
        device3_home = self.tmp_path / "device3-home"
        with mock.patch.dict(os.environ, {"GENOMI_HOME": str(device3_home), "GENOMI_SESSION_ID": "device3-session"}):
            prep = call_operation("active_genome_index.prepare_transfer", {})
            recipient = prep["recipient"]

        transfer_path = self.tmp_path / "encrypted.agi.age"
        transferred = call_operation(
            "active_genome_index.export_transfer",
            {
                "agi_snapshot_id": snapshot_id,
                "destination": str(transfer_path),
                "recipient": recipient,
                "include_personal_evidence": True,
                "confirmed_by_user": True,
            },
        )
        self.assertEqual(transferred["carried_prediction_models"], ["alphagenome_avi"])
        self.assertTrue(transferred["carried_finding_snapshots"])
        enc_evidence = transfer_path.with_name(transferred["evidence_file_name"])
        self.assertTrue(enc_evidence.is_file())

        with mock.patch.dict(os.environ, {"GENOMI_HOME": str(device3_home), "GENOMI_SESSION_ID": "device3-session"}):
            restored_tx = call_operation(
                "active_genome_index.restore_transfer",
                {
                    "backup": str(transfer_path),
                    "sha256": transferred["sha256"],
                    "evidence": str(enc_evidence),
                    "evidence_sha256": transferred["evidence_sha256"],
                    "user_nickname": "Device3User",
                    "confirmed_by_user": True,
                },
            )
            self.assertEqual(restored_tx["restored_prediction_models"], ["alphagenome_avi"])
            self.assertTrue(restored_tx["restored_finding_snapshots"])

            queried_tx = call_operation(QUERY_OP, {"min_phred": 20.0})
            self.assertEqual(queried_tx["status"], "completed")
            self.assertEqual(queried_tx["snapshot_binding"], "origin_snapshot_matched")
            self.assertEqual(len(queried_tx["variants"]), 4)

        # 3) Cross-genome evidence bundle is refused (fail-closed snapshot binding).
        other_vcf = self.tmp_path / "other.vcf"
        other_vcf.write_text(
            "##fileformat=VCFv4.2\n"
            "##contig=<ID=chr1,length=248956422>\n"
            "##FORMAT=<ID=GT,Number=1,Type=String,Description=\"Genotype\">\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tOTHER\n"
            "chr1\t9999\t.\tC\tT\t99\tPASS\t.\tGT\t0/1\n",
            encoding="utf-8",
        )
        call_operation("genomi.parse_source", {"source": str(other_vcf)})
        other_agi = runtime_context.active_agi_record()
        other_backup = self.tmp_path / "other.agi"
        other_exp = call_operation(
            "active_genome_index.export_backup",
            {
                "agi_snapshot_id": other_agi["agi_snapshot_id"],
                "destination": str(other_backup),
                "confirmed_by_user": True,
            },
        )
        device4_home = self.tmp_path / "device4-home"
        with mock.patch.dict(os.environ, {"GENOMI_HOME": str(device4_home), "GENOMI_SESSION_ID": "device4-session"}):
            with self.assertRaises(OperationError) as ctx:
                call_operation(
                    "active_genome_index.restore_backup",
                    {
                        "backup": str(other_backup),
                        "sha256": other_exp["sha256"],
                        "evidence_bundle": str(bundle_path),
                        "evidence_bundle_sha256": exported["evidence_bundle_sha256"],
                        "user_nickname": "Device4User",
                        "confirmed_by_user": True,
                    },
                )
            self.assertEqual(ctx.exception.details.get("reason"), "evidence_bundle_snapshot_mismatch")
