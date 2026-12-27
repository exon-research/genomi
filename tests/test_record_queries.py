"""Verify complete overlapping observations and caller-supplied interval masks."""

import gzip
import hashlib
import random
from unittest.mock import patch

import pytest

from genomi import GenomeTables, project_haplotypes
from genomi.active_genome_index.interval_mask import read_mask
from genomi.operations import OperationError, call_operation
from genomi.runtime import context
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_multi_intake import vcf

OP = "active_genome_index.query_records"


class RegionObservations(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        source = vcf(
            self.genomi_home / "windows.vcf",
            "chr1 95 del GCTCTGC G . PASS . GT:PS:AD 0|1:95:12,17",
            "chr1 100 rs123 G T,C . PASS . GT:PS:AD 2|1:95:0,17,12",
            "chr1 100 rs123 G T,C . PASS . GT:PS:AD 2|1:110:0,19,9",
            "chr1 102 low A C 5 q10 . GT 0/1",
            "chr1 103 . T G . . . GT ./.",
            "chr1 104 . G <NON_REF> . PASS END=110 GT 0/0",
            "chr1 111 . T A . PASS . GT ./1",
            "chr1 112 . T C . PASS . GT 1",
            *(f"chr1 201 rs{i} G A . PASS . GT 0/1" for i in range(48)),
        )["path"]
        self.tool("genomi.parse_source", source=source, genome_build="GRCh38", auto_reference_fasta=False)

    def test_declared_limits_apply_to_retained_records_and_table_joins(self):
        source = self.genomi_home / "contigs.vcf"
        vcf(
            source,
            "chrM 16569 . A G . PASS . GT 1/0",
            "chrUn_KI270442v1 392061 . A G . PASS . GT 1/0",
            build="GRCh38\n##contig=<ID=chrM,length=16569>\n##contig=<ID=chrUn_KI270442v1,length=392061>",
        )
        self.tool("genomi.parse_source", source=str(source), genome_build="GRCh38", auto_reference_fasta=False)
        source.unlink()
        with GenomeTables(workspace=self.genomi_home) as genome:
            for chrom, last in [("MT", 16569), ("chrUn_KI270442v1", 392061)]:
                sites = [(last, last), (last, last + 1), (last + 1, last + 1)]
                regions = [f"{chrom}:{a}-{b}" for a, b in sites]
                rows = [{"chrom": chrom, "pos": a, "end": b} for a, b in sites]
                queried = self.tool(OP, regions=regions)["regions"]
                joined = list(genome.join_sites(rows, genome_build="GRCh38"))
                for inside, crossing, empty in [queried, joined]:
                    self.assertEqual(project_haplotypes(inside, "A").pairs, (("A", "G"),))
                    self.assertEqual(crossing["coverage_state"], "data_returned")
                    self.assertEqual(project_haplotypes(crossing, "AA").reason, "outside_declared_contig")
                    self.assertEqual(empty["coverage_state"], "out_of_scope_for_input")
                    self.assertEqual(empty["reason"], "outside_declared_contig")

    def test_anchor_projection_does_not_extend_reference_support(self):
        src = vcf(
            self.genomi_home / "anchors.vcf",
            "1 10 . AC A . PASS . GT 0/0",
            "1 12 . A G . PASS . GT 1|0",
            "1 248956422 . A G . PASS . GT 0/1",
        )["path"]
        self.tool("genomi.parse_source", source=src, genome_build="GRCh38", auto_reference_fasta=False)
        regions = ["1:10-12", "1:11", "1:248956422", "1:248956422-248956423"]
        common, interior, last, over = self.tool(OP, regions=regions)["regions"]
        self.assertEqual(common["records"][0]["end"], 10)
        self.assertEqual(project_haplotypes(common, "ACA").pairs, (("ACA", "ACG"),))
        self.assertEqual(project_haplotypes(common, "ATA").reason, "reference_mismatch")
        self.assertEqual(project_haplotypes(interior, "C").reason, "no_records")
        self.assertEqual(project_haplotypes(last, "A").pairs, (("A", "G"),))
        self.assertEqual(project_haplotypes(over, "AA").reason, "outside_assembly_contig")
        self.assertEqual(over["records"], last["records"])
        outside = self.tool(OP, regions=["1:248956423"])
        self.assertEqual(outside["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(outside["regions"][0]["coverage_state"], "out_of_scope_for_input")

    def test_projection_reports_retained_missing_reference(self):
        source = vcf(self.genomi_home / "unresolved.vcf", "chr1 10 . . T . PASS . GT 0|1")
        self.tool("genomi.parse_source", source=source["path"], genome_build="GRCh38", auto_reference_fasta=False)
        group = self.tool(OP, regions=["1:10"])["regions"][0]
        self.assertIsNone(group["records"][0]["ref"])
        result = project_haplotypes(group, "A")
        self.assertEqual((result.pairs, result.reason, result.record_index), ((), "incomplete_call", 0))

    def test_project_retained_observations_without_hiding_failures(self):
        regions = self.tool(OP, regions=["1:102", "chr1:102-103", "1:100", "1:109"])["regions"]
        single = project_haplotypes(regions[0], "A")
        self.assertEqual(single.pairs, (("A", "C"),))
        self.assertEqual(single.unverified_filters, (0,))
        self.assertEqual(project_haplotypes(regions[1], "AT").reason, "incomplete_call")
        self.assertEqual(project_haplotypes(regions[2], "G").reason, "crosses_boundary")
        self.assertEqual(project_haplotypes(regions[3], "T").pairs, ())

    def test_inclusive_spans_repeats_allele_order_and_source_classes(self):
        q = self.tool(OP, regions=["1:100", "chr1:102-112", "1:100", "1:113", "1:108"])
        first, second, repeat, empty, last = q["regions"]
        self.assertEqual(first, repeat)
        self.assertEqual(q["agi_snapshot_id"], context.active_agi_record()["agi_snapshot_id"])
        self.assertEqual(q["evidence_envelope"]["answer_readiness"], "scoped_answer_only")
        self.assertFalse(q["evidence_envelope"]["negative_inference"]["allowed"])
        self.assertEqual(q["record_overlaps"], 12)
        self.assertEqual(empty["coverage_state"], "in_scope_empty")
        self.assertEqual(empty["records"], [])
        self.assertEqual([row["pos"] for row in first["records"]], [95, 100, 100])
        a, b, c = first["records"]
        self.assertEqual(a["end"], 101)
        self.assertEqual((b["genotype"], b["alts"], b["allele_counts"]), ("2|1", ["T", "C"], [0, 1, 1]))
        self.assertEqual(b["sample"], {"GT": "2|1", "PS": "95", "AD": "0,17,12"})
        self.assertEqual(c["sample"]["PS"], "110")
        self.assertLess(b["record_offset"], c["record_offset"])
        low, missing, block, partial, haploid = second["records"]
        self.assertEqual((low["filter"], low["allele_counts"]), ("q10", [1, 1]))
        self.assertIsNone(missing["allele_counts"])
        self.assertIsNone(partial["allele_counts"])
        self.assertEqual(haploid["allele_counts"], [0, 1])
        self.assertEqual(last["records"], [block])
        self.assertEqual(block["span_basis"], "indexed_reference_run")
        self.assertEqual((block["record_kind"], block["info_raw"]), ("reference_block", "END=110"))

    def test_every_row_survives_host_presentation_and_empty_has_no_negative_inference(self):
        result = self.tool(OP, regions=["chr1:201"] * 30)
        self.assertEqual(result["record_overlaps"], 1440)
        expected = [f"rs{i}" for i in range(48)]
        self.assertEqual([[r["id"] for r in e["records"]] for e in result["regions"]], [expected] * 30)
        empty = self.tool(OP, regions=["1:113-122"])
        self.assertEqual(empty["coverage_state"], "in_scope_empty")
        self.assertEqual(empty["evidence_envelope"]["finding_state"], "not_observed_in_consulted_scope")
        self.assertFalse(empty["evidence_envelope"]["negative_inference"]["allowed"])

    def test_joint_reference_runs_and_copy_number_spans_survive_import(self):
        src = vcf(
            self.genomi_home / "joint.vcf",
            "1 10 . A G,<*> . PASS END=35 GT:LEN 0/0:21",
            "1 40 . A G,<NON_REF> . PASS . GT:LEN 0/0:11",
            "1 60 . A <CN0>,<CN3> . PASS END=80;SVLEN=20,20 GT 1/2",
        )["path"]
        self.tool("genomi.parse_source", source=src, genome_build="GRCh38", auto_reference_fasta=False)
        groups = self.tool(OP, regions=["1:30", "1:31", "1:50", "1:51", "1:75", "1:81"])["regions"]
        self.assertEqual([[row["end"] for row in g["records"]] for g in groups],
                         [[30], [], [50], [], [80], []])
        self.assertEqual(groups[0]["records"][0]["span_basis"], "vcf_reference_block")
        self.assertEqual(groups[4]["records"][0]["allele_counts"], [0, 1, 1])

    def test_symbolic_reference_consumption_and_retained_format_fields(self):
        src = vcf(
            self.genomi_home / "structural.vcf",
            "1 10 . A <DEL> . PASS SVLEN=-20 GT:DB:RAW 0/1:1:9",
            "1 40 . A <INS> . PASS SVLEN=20 GT 0/1",
            "1 70 . T <DUP:TANDEM>,<INV> . PASS SVLEN=10,15 GT 1/2",
            "1 90 . G <DEL> . PASS END=110;SVLEN=20 GT 0/0",
            "1 120 . T <CNV> . PASS SVLEN=6 GT 0/1",
            "1 130 . G G[2:100[ . PASS SVLEN=50 GT 0/1",
        )["path"]
        self.tool("genomi.parse_source", source=src, genome_build="GRCh38", auto_reference_fasta=False)
        spans = ["1:30", "1:31", "1:41", "1:85", "1:86", "1:90", "1:91", "1:126", "1:131"]
        groups = self.tool(OP, regions=spans)["regions"]
        self.assertEqual([[row["end"] for row in g["records"]] for g in groups],
                         [[30], [], [], [85], [], [90], [], [126], []])
        self.assertEqual(groups[0]["records"][0]["sample"], {"GT": "0/1", "DB": "1", "RAW": "9"})
        self.assertEqual(groups[5]["records"][0]["span_basis"], "reference_anchor_only")

    def test_mask_union_is_evaluated_separately_on_each_full_record(self):
        track = self.genomi_home / "confidence.bed.gz"
        content = b"#mask\nchr1\t99\t101\tx\n1\t96\t99\nchr1\t97\t101\n1\t102\t110\n"
        track.write_bytes(gzip.compress(content))
        params = {"regions": ["1:100", "1:102", "1:105-111"], "mask": {"bed": str(track), "genome_build": "hg38"}}
        result = self.tool(OP, **params)
        self.assertEqual(result["mask"]["uncompressed_sha256"], hashlib.sha256(content).hexdigest())
        self.assertEqual(result["evidence_envelope"]["coverage"]["consulted_sources"],
                         ["active_genome_index", "supplied_bed_mask"])
        first, second, last = result["regions"]
        self.assertEqual([e["mask_overlap"] for e in result["regions"]], ["full", "none", "partial"])
        self.assertEqual(first["records"][0]["mask_overlap"], "partial")
        self.assertEqual(first["records"][0]["mask_covered_bases"], 5)
        self.assertEqual(second["records"][0]["mask_covered_bases"], 0)
        self.assertEqual(last["mask_covered_bases"], 6)
        self.assertEqual(last["records"][0]["mask_covered_bases"], 7)

    def test_mask_assembly_cannot_silently_confirm_an_ambiguous_sample(self):
        src = self.genomi_home / "unknown.vcf"
        src.write_text(
            "##fileformat=VCFv4.2\n##contig=<ID=chr1>\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
            "chr1\t1\t.\tA\tG\t.\tPASS\t.\tGT\t0/1\n"
        )
        self.tool("genomi.parse_source", source=str(src), auto_reference_fasta=False)
        bed = self.genomi_home / "assumed.bed"
        bed.write_text("1\t0\t1\n")
        query = dict(regions=["1:1"], mask={"bed": str(bed), "genome_build": "GRCh38"})
        with pytest.raises(OperationError) as error:
            call_operation(OP, query)
        self.assertEqual(error.value.code, "needs_input")
        result = self.tool(OP, genome_build="GRCh38", **query)
        self.assertEqual(result["regions"][0]["mask_overlap"], "full")

    def test_input_and_scope_errors_never_look_like_empty_results(self):
        track = self.genomi_home / "bad.bed"
        track.write_text("chr2\t130\t100\n")
        for query, code in [
            ({"regions": []}, "invalid_params"),
            ({"regions": ["1:0"]}, "needs_input"),
            ({"regions": ["1:200-190"]}, "needs_input"),
            ({"regions": ["1:111"] * 501}, "invalid_params"),
            ({"regions": ["1:201"] * 105}, "invalid_params"),
            ({"regions": ["1:100"], "genome_build": "GRCh37"}, "out_of_scope_for_input"),
            ({"regions": ["1:100"], "mask": {"bed": str(track)}}, "invalid_params"),
            ({"regions": ["1:100"], "mask": {"bed": str(track), "genome_build": "hg19"}}, "out_of_scope_for_input"),
            ({"regions": ["1:100"], "mask": {"bed": str(track), "genome_build": "hg38"}}, "needs_input"),
        ]:
            with self.subTest(code=code), pytest.raises(OperationError) as err:
                call_operation(OP, query)
            self.assertEqual(err.value.code, code)

    def test_revision_stays_bound_across_profile_switch_and_revoke(self):
        original = context.active_agi_record()["agi_id"]
        alt = vcf(self.genomi_home / "second.vcf", "chr1 100 . A G . PASS . GT 0/1")["path"]
        self.tool("genomi.parse_source", source=alt, genome_build="GRCh38", auto_reference_fasta=False)
        self.assertEqual(self.tool(OP, regions=["1:100"])["record_overlaps"], 1)
        self.assertEqual(self.tool(OP, agi_id=original, regions=["1:100"])["record_overlaps"], 3)
        self.tool("active_genome_index.revoke_access", agi_id=original)
        with pytest.raises(OperationError):
            call_operation(OP, {"agi_id": original, "regions": ["1:100"]})

    def test_shared_limit_accepts_exact_capacity_including_subsequent_empty_regions(self):
        with patch("genomi.active_genome_index.record_queries.MAX_RECORDS", 3):
            result = self.tool(OP, regions=["1:100", "1:113"])
            self.assertEqual([len(e["records"]) for e in result["regions"]], [3, 0])
            with pytest.raises(OperationError) as err:
                call_operation(OP, {"regions": ["1:100", "1:113", "1:102"]})
            self.assertEqual(err.value.details["region_index"], 2)


def test_unsorted_mask_matches_explicit_base_sets_on_disjoint_queries(tmp_path):
    rng = random.Random(5171)
    intervals = [(start, start + rng.randint(1, 9)) for start in rng.sample(range(300), 55)]
    bases = {n for start, end in intervals for n in range(start + 1, end + 1)}
    bed = tmp_path / "test.bed"
    bed.write_text("".join(f"chrM\t{s}\t{e}\t.\n" for s, e in intervals))
    spans = [("MT", n, n + rng.randrange(10)) for n in range(1, 320, 6)]
    mask = read_mask(bed, spans)
    for chrom, start, end in spans:
        expected = len(bases.intersection(range(start, end + 1)))
        assert mask.coverage(chrom, start, end)["mask_covered_bases"] == expected


@pytest.mark.parametrize("line", ["chr1\t10\t\t20\n", "chr1\t\t10\t20\n", "\t10\t20\t25\n"])
def test_bed_name_cannot_substitute_for_a_missing_coordinate(tmp_path, line):
    path = tmp_path / "partial.bed"
    path.write_text(line)
    with pytest.raises(ValueError, match="Invalid BED interval"):
        read_mask(path, [("1", 13, 13)])
