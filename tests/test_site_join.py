"""Real MCP calls and local-only synthetic tables. No prior test state is used."""

import gzip
import hashlib
import json
import random
from unittest.mock import patch

from genomi.operations import call_operation
from genomi.runtime import context
from genomi.runtime.row_export import RowWriter
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_multi_intake import vcf

JOIN = "active_genome_index.join_sites"
VCF = "##fileformat=VCFv4.2\n##reference=GRCh38\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"


class JoinSites(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        root = self.genomi_home
        root.mkdir(parents=True, exist_ok=True)
        sample = vcf(
            root / "calls.vcf",
            "chr1 97 del CGTA C . PASS . GT:AD 0/1:20,11",
            "chr1 100 v A T,C . PASS . GT:PS:AD 2|0:97:12,0,14",
            "chr1 100 v A T,C . q10 . GT:PS:AD 1/2:100:0,17,18",
            "chr1 110 . G C . PASS . GT ./1",
            "chr1 115 . T <NON_REF> . PASS END=127 GT:DP 0/0:39",
            "chr1 130 . CTG CAG . PASS . GT 1/1",
            "chr1 141 . T C . PASS . GT 1",
            "chrM 20 . A T . PASS . GT 1",
        )
        self.tool("genomi.parse_source", source=sample["path"], genome_build="GRCh38", auto_reference_fasta=False)
        self.sites = root / "panel.txt.gz"
        self.output = root / "observed.jsonl"
        self.options = {"sites": str(self.sites), "output": str(self.output), "genome_build": "GRCh38"}

    def panel(self, text, **kwargs):
        self.sites.write_bytes(gzip.compress(text.encode()))
        result = self.tool(JOIN, **{**self.options, **kwargs})
        if kwargs.get("error"):
            self.assertFalse(self.output.exists())
            return result
        data = self.output.read_bytes()
        rows = [json.loads(line) for line in data.splitlines()]
        self.assertEqual(result["joined_sites_export"], {
            "row_count": len(rows), "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        })
        self.assertEqual(result["agi_snapshot_id"], context.active_agi_record()["agi_snapshot_id"])
        self.assertEqual(result["sites"]["uncompressed_sha256"], hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.output.unlink()
        return result, rows

    def test_unfiltered_variants_and_controls_with_independent_mask_spans(self):
        bed = self.genomi_home / "mask.bed"
        bed.write_text("1\t99\t100\nchr1\t98\t99\n1\t99\t100\n")
        raw = VCF + (
            "1\t100\tv\ta\tc,t\t.\t.\tSTR=a%2Cb|x\n"
            "1\t100\tv\tA\tG\t.\t.\t.\n"
            "1\t110\t.\tG\tC\t.\t.\t.\n"
            "1\t127\t.\tT\tG\t.\t.\t.\n"
            "1\t128\t.\tG\tC\t.\t.\t.\n"
        )
        result, rows = self.panel(raw, mask={"bed": str(bed), "genome_build": "hg38"})
        self.assertEqual((result["site_count"], result["overlapping_sites"], result["record_overlaps"]), (5, 4, 8))
        self.assertEqual([r["site_number"] for r in rows], [1, 2, 3, 4, 5])
        self.assertEqual(rows[0]["site"]["INFO"], "STR=a%2Cb|x")
        self.assertEqual(rows[0]["mask_overlap"], "full")
        spanning, first, second = rows[0]["records"]
        self.assertEqual((spanning["mask_overlap"], spanning["mask_covered_bases"]), ("partial", 2))
        self.assertEqual(first["sample"]["PS"], "97")
        self.assertEqual(first["allele_links"], [
            {"site_alt_index": 2, "sample_alt_index": 1, "basis": "exact", "copies": 0},
            {"site_alt_index": 1, "sample_alt_index": 2, "basis": "exact", "copies": 1},
        ])
        self.assertEqual((second["filter"], second["allele_counts"]), ("q10", [0, 1, 1]))
        self.assertEqual([r["allele_links"] for r in rows[1]["records"]], [[], [], []])
        self.assertIsNone(rows[2]["records"][0]["allele_links"][0]["copies"])
        self.assertEqual(rows[3]["records"][0]["record_kind"], "reference_block")
        self.assertEqual(rows[4]["records"], [])
        defaults = {d["parameter"]: d["value"] for d in result["defaults_applied"]}
        self.assertFalse(defaults["overlaps_only"])
        narrowed, joined = self.panel(raw, overlaps_only=True, mask={"bed": str(bed), "genome_build": "hg38"})
        self.assertEqual(joined, rows[:4])
        self.assertEqual(narrowed["site_count"], 5)

    def test_padded_alleles_need_reference_agreement_and_keep_original_coordinates(self):
        _, rows = self.panel(
            "chrom\tpos\tref\talt\n1\t131\tT\tA\n1\t130\tGTG\tGAG\n1\t130\tCTG\tCAG\n"
            "1\t130\tCTG\t<DEL>\n1\t140\tCT\tCC\n"
        )
        padded, disagree, exact, symbolic, haploid = [x["records"][0] for x in rows]
        self.assertEqual(padded["pos"], 130)
        self.assertEqual(padded["allele_links"][0]["basis"], "trimmed")
        self.assertEqual(padded["allele_links"][0]["copies"], 2)
        self.assertEqual(disagree["allele_links"], [])
        self.assertEqual(exact["allele_links"][0]["basis"], "exact")
        self.assertEqual(symbolic["allele_links"], [])
        self.assertEqual(haploid["allele_links"][0]["copies"], 1)

    def test_coordinate_columns_keep_all_terms_and_unresolved_cells(self):
        panel = (
            "#genome_build=GRCh37\n#HmPOS_build=GRCh38\n"
            "hm_chr\thm_pos\tlabel\teffect_allele\teffect_weight\tinfo\n"
            "1\t100\tα\tC\t0.0000010\t\n1\t.\tβ\tA\t2\t.\nMT\t20\tγ\tA\t1.0\t3\n1\t100\tα\tC\t-1\t\n"
        )
        mapping = {"chrom": "hm_chr", "pos": "hm_pos"}
        result, rows = self.panel(panel, columns=mapping)
        self.assertEqual(result["unplaced_sites"], 1)
        self.assertEqual(rows[0]["site"]["effect_weight"], "0.0000010")
        self.assertEqual(rows[0]["site"]["info"], "")
        self.assertEqual(rows[0]["records"], rows[-1]["records"])
        self.assertEqual(rows[1]["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(rows[2]["records"][0]["allele_counts"], [0, 1])
        self.assertEqual(self.panel(panel.replace("build=GRCh38", "build=GRCh37"), columns=mapping, error=True)["error"],
                         "out_of_scope_for_input")

    def test_many_unsorted_regions_agree_with_independent_coordinates_after_indexing(self):
        rng = random.Random(823)
        coords = [(rng.randint(80, 150), rng.randint(0, 6)) for _ in range(1400)]
        panel = "chrom\tpos\tend\n" + "".join(f"1\t{x}\t{x+w}\n" for x, w in coords)
        controls = [(97, 100), (100, 100), (100, 100), (110, 110), (115, 127), (130, 132), (141, 141)]
        for spans in (30, 1):
            with patch("genomi.active_genome_index.site_lookup._MAX_SPANS", spans):
                _, rows = self.panel(panel)
                self.assertEqual(
                    [[(r["pos"], r["end"]) for r in row["records"]] for row in rows],
                    [[(a, b) for a, b in controls if a <= x+w and b >= x] for x, w in coords],
                )

    def test_empty_intersection_and_symbolic_overlap(self):
        result, rows = self.panel("chrom\tpos\n2\t3\n", overlaps_only=True)
        self.assertEqual(rows, [])
        self.assertEqual(result["coverage_state"], "in_scope_empty")
        self.assertFalse(result["evidence_envelope"]["negative_inference"]["allowed"])
        _, rows = self.panel(VCF + "1\t90\t.\tC\t<DEL>\t.\t.\tSVLEN=-7\n")
        self.assertEqual(rows[0]["end"], 97)
        self.assertEqual(rows[0]["records"][0]["id"], "del")

    def test_invalid_late_row_or_wrong_header_leaves_no_file(self):
        good = "chrom\tpos\n1\t100\n"
        for text in (
            good + "1\t-1\n", good + "1\t0\n", good + "1\t9999999999\n", good + "1\t10\t\n",
            "chrom\tpos\tpos\n1\t100\t100\n", "chrom\tpos\tend\n1\t111\t110\n",
            VCF.replace("\tINFO\n", "\tINFO\tFORMAT\tperson\n") + "1\t100\t.\tA\tC\t.\t.\t.\tGT\t0/1\n",
            VCF.replace("GRCh38", "GRCh37") + "1\t100\t.\tA\tC\t.\t.\t.\n",
        ):
            with self.subTest(text=text):
                self.assertIn(self.panel(text, error=True)["error"], {"needs_input", "out_of_scope_for_input"})

    def test_permission_changes_and_existing_destination(self):
        self.sites.write_text("chrom\tpos\n1\t100\n1\t110\n")
        self.output.write_text("existing")
        self.assertEqual(self.tool(JOIN, error=True, **self.options)["error"], "row_export_failed")
        self.assertEqual(self.output.read_text(), "existing")
        self.output.unlink()
        write = RowWriter.write
        agi_id = context.active_accessible_agi_record()["agi_id"]

        def cancel(writer, row):
            write(writer, row)
            if writer.count == 1:
                call_operation("active_genome_index.revoke_access", {"agi_id": agi_id})

        with patch.object(RowWriter, "write", cancel):
            self.assertEqual(self.tool(JOIN, error=True, **self.options)["error"], "active_genome_index_approval_required")
        self.assertFalse(self.output.exists())
