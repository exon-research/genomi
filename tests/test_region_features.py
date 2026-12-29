"""Exercise interval annotation and its evidence envelope through MCP."""

import gzip

from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


def gtf_row(kind="gene", chrom="chr1"):
    return f'{chrom}\tfixture\t{kind}\t100\t200\t.\t-\t.\tgene_id "G1"; gene_name "EXAMPLE";\n'


class RegionFeatures(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.genomi_home.mkdir(exist_ok=True)
        self.gtf = self.genomi_home / "genes.gtf"
        self.bed = self.genomi_home / "regulatory.bed"

    def query(self, region="1:105", **params):
        return self.tool("region.retrieve_features", assembly="GRCh38", region=region, **params)

    def test_classification_and_tss_survive_display_limits_and_row_permutations(self):
        for kinds in (("gene", "exon"), ("exon", "gene")):
            self.gtf.write_text("".join(gtf_row(kind) for kind in kinds))
            first = self.query(gencode_gtf=str(self.gtf), limit=1)
            both = self.query(gencode_gtf=str(self.gtf), limit=2)
            self.assertEqual(first["coverage"]["matched_feature_count"], 2)
            self.assertEqual(first["features"], both["features"][:1])
            self.assertEqual(first["classification"], both["classification"])
            self.assertEqual(first["classification"]["dominant_feature_class"], "gene")
            self.assertEqual(first["classification"]["nearest_tss_position"], 200)
            filtered = self.query(gencode_gtf=str(self.gtf), min_overlap_bp=2)
            self.assertEqual(filtered["coverage"]["returned_feature_count"], 0)
            self.assertEqual(filtered["coverage"]["below_threshold_feature_count"], 2)
            self.assertEqual(filtered["classification"]["dominant_feature_class"], "unclassified")
            self.assertEqual(filtered["classification"]["nearest_tss_position"], 200)

    def test_intergenic_requires_gene_records_on_the_queried_chromosome(self):
        for rows in (gtf_row(chrom="chr2"), gtf_row("exon")):
            self.gtf.write_text(rows)
            empty = self.query("1:201", gencode_gtf=str(self.gtf))
            self.assertFalse(empty["coverage"]["gene_annotations_available"])
            self.assertEqual(empty["classification"]["dominant_feature_class"], "unclassified")
        self.gtf.write_text(gtf_row(chrom="chrM"))
        result = self.query("MT:201", gencode_gtf=str(self.gtf))
        self.assertTrue(result["coverage"]["gene_annotations_available"])
        self.assertEqual(result["classification"]["dominant_feature_class"], "intergenic")
        self.assertEqual(result["classification"]["distance_to_nearest_TSS"], 1)

    def test_empty_bed_search_has_no_gene_classification(self):
        self.bed.write_text("track name=fixture db=hg38\nchr1\t105\t106\tE1\n")
        empty = self.query(encode_ccre_bed=str(self.bed))
        self.assertEqual(empty["coverage_state"], "in_scope_empty")
        self.assertEqual(empty["evidence_envelope"]["finding_state"], "not_observed_in_consulted_scope")
        self.assertFalse(empty["coverage"]["gene_annotations_available"])
        self.assertEqual(empty["classification"]["dominant_feature_class"], "unclassified")
        match = self.query("1:106", encode_ccre_bed=str(self.bed))
        self.assertEqual(match["features"][0]["feature_id"], "E1")
        filtered = self.query("1:106", encode_ccre_bed=str(self.bed), min_overlap_bp=2)
        self.assertEqual(filtered["coverage"]["below_threshold_feature_count"], 1)
        self.assertEqual(filtered["classification"]["dominant_feature_class"], "unclassified")

    def test_display_limit_and_minimum_overlap_are_independent(self):
        self.gtf.write_text(gtf_row() + gtf_row("exon"))
        self.bed.write_text("chr1\t199\t205\tE3\n")
        result = self.query(
            "1:200-205", gencode_gtf=str(self.gtf), encode_ccre_bed=str(self.bed), limit=1, min_overlap_bp=2,
        )
        self.assertEqual(result["coverage"]["below_threshold_feature_count"], 2)
        self.assertEqual([r["overlap_bp"] for r in result["features"]], [6])
        self.assertEqual(result["classification"]["dominant_feature_class"], "candidate_cis_regulatory_element")
        self.assertEqual(result["classification"]["distance_to_nearest_TSS"], 0)

    def test_invalid_intervals_and_empty_partial_search_have_no_evidence(self):
        self.gtf.write_text("not readable as GTF\n")
        self.bed.write_text("chr1\t105\t106\tE1\n")
        result = self.query(gencode_gtf=str(self.gtf), encode_ccre_bed=str(self.bed))
        self.assertEqual(result["coverage_state"], "source_unavailable")
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
        outside = self.query("1:248956423", encode_ccre_bed=str(self.bed))
        self.assertEqual(outside["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(outside["evidence_envelope"]["finding_state"], "not_assessed")

    def test_unreadable_or_invalid_tracks_cannot_support_a_clean_search(self):
        for field, text in [
            ("gencode_gtf", "not a GTF\n"),
            ("gencode_gtf", "#comment only\n"),
            ("gencode_gtf", gtf_row() + "damaged row\n"),
            ("gencode_gtf", gtf_row().replace("100\t200", "200\t100")),
            ("gencode_gtf", "##assembly=GRCh37\n" + gtf_row()),
            ("gencode_gtf", "##description: annotation of the human genome (GRCh37)\n" + gtf_row()),
            ("gencode_gtf", gtf_row().replace("100\t200", "100\t248956423")),
            ("encode_ccre_bed", ""),
            ("encode_ccre_bed", "chr1\t-1\t8\n"),
            ("encode_ccre_bed", "chr1\t1a\t2\n"),
            ("encode_ccre_bed", ".\t1\t2\n"),
            ("encode_ccre_bed", "chr1\t1\t1\n"),
            ("encode_ccre_bed", "track db=hg19\nchr1\t100\t110\n"),
        ]:
            with self.subTest(text=text):
                path = self.gtf if field == "gencode_gtf" else self.bed
                path.write_text(text)
                result = self.query(**{field: str(path)})
                self.assertEqual(result["coverage_state"], "source_unavailable")
                self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")

    def test_truncated_genes_do_not_erase_valid_regulatory_evidence(self):
        broken = self.gtf.with_suffix(".gtf.gz")
        broken.write_bytes(gzip.compress(gtf_row().encode())[:-5])
        self.bed.write_text("chr1\t104\t105\tE2\n")
        result = self.query(gencode_gtf=str(broken), encode_ccre_bed=str(self.bed))
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["coverage"]["unavailable_source_count"], 1)
        self.assertFalse(result["coverage"]["gene_annotations_available"])
        self.assertEqual([row["feature_id"] for row in result["features"]], ["E2"])

    def test_invalid_query_contigs_cannot_be_clean_empty_searches(self):
        self.gtf.write_text(gtf_row())
        for chrom in (".", "chr.", "chr"):
            with self.subTest(chrom=chrom):
                result = self.query(f"{chrom}:105", gencode_gtf=str(self.gtf))
                self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
                self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")

    def test_equidistant_genes_have_a_stable_representative(self):
        left = gtf_row().replace("100\t200", "80\t90")
        right = gtf_row().replace("100\t200", "110\t120").replace("\t-\t", "\t+\t").replace("G1", "G2")
        same = left.replace("G1", "G3")
        for text in (right + left + same, left + same + right, same + right + left):
            self.gtf.write_text(text)
            result = self.query("1:100", gencode_gtf=str(self.gtf))
            classification = result["classification"]
            self.assertEqual(classification["distance_to_nearest_TSS"], 10)
            self.assertEqual(classification["nearest_tss_feature_id"], "G1")
            self.assertEqual(classification["nearest_tss_position"], 90)
