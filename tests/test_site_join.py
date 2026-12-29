"""Real MCP calls and local-only synthetic tables. No prior test state is used."""

import gzip
import hashlib
import json
import random
import zipfile
from unittest.mock import patch

from genomi.operations import call_operation
from genomi.runtime import context
from genomi.runtime.primary_sequences import PRIMARY
from genomi.runtime.row_export import RowWriter
from genomi.tables import GenomeTables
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

    def test_primary_bounds_in_exports_with_and_without_empty_rows(self):
        rows = [{"chrom": "chr1", "pos": 248956423}]
        with GenomeTables(workspace=self.genomi_home) as genome:
            for only in (False, True):
                table = genome.join_sites(rows, genome_build="GRCh38", overlaps_only=only)
                self.assertEqual(table.result["coverage_state"], "out_of_scope_for_input")
                if only:
                    self.assertEqual(list(table), [])
                else:
                    entry, = table
                    self.assertEqual(entry["reason"], "outside_assembly_contig")
                    self.assertEqual(entry["coverage_state"], "out_of_scope_for_input")

    def test_site_vcf_must_match_the_retained_contig_and_fit_its_own_header(self):
        sample = self.genomi_home / "old.vcf"
        sample.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh37\n##contig=<ID=chrM,length=16571>\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
            "chrM\t20\t.\tA\tT\t.\tPASS\t.\tGT\t1\n"
        )
        self.tool("genomi.parse_source", source=str(sample), genome_build="GRCh37", auto_reference_fasta=False)
        sample.unlink()
        header = VCF.replace("GRCh38", "GRCh37")
        self.options["genome_build"] = "GRCh37"
        for declaration, alt in [
            ("length=16569", "T"), (f"M5={PRIMARY['GRCh37']['MT'][1]}", "T"), ("length=16571", "T,?"),
        ]:
            with self.subTest(declaration=declaration, alt=alt):
                self.output = self.genomi_home / f"observed-{declaration}.jsonl"
                self.options["output"] = str(self.output)
                text = header.replace("#CHROM", f"##contig=<ID=MT,{declaration}>\n#CHROM")
                result = self.panel(text + f"MT\t20\t.\tA\t{alt}\t.\tPASS\t.\n", error=True)
                self.assertEqual(result["error"], "needs_input")
        self.output = self.genomi_home / "valid.jsonl"
        self.options["output"] = str(self.output)
        _, rows = self.panel(header + "MT\t20\t.\tA\tT\t.\tPASS\t.\n")
        self.assertEqual(rows[0]["records"][0]["allele_links"][0]["copies"], 1)

    def test_python_tables_local_and_shared_workspace(self):
        rows = [{"chrom": "chr1", "pos": pos, "label": "π" if i else None}
                for i, pos in enumerate([100, 100, 140])]
        for call in (None, lambda name, params: self.tool(name, **params)):
            with self.subTest(call=call), GenomeTables(call, workspace=self.genomi_home) as genome:
                first = genome.join_sites(iter(rows), genome_build="GRCh38")
                self.assertEqual(first.result["agi_snapshot_id"], genome.agi_snapshot_id)
                self.assertEqual(len(first), 3)
                a, b, c = first
                self.assertEqual(a["site"], {"chrom": "chr1", "pos": "100", "label": ""})
                self.assertEqual(b["site"]["label"], "π")
                self.assertEqual(c["records"], [])
                self.assertEqual(a["records"][1]["sample"]["PS"], "97")
                second = genome.join_sites(rows, genome_build="GRCh38", overlaps_only=True)
                self.assertEqual(list(second), list(first)[:2])
                self.assertEqual(second.result["site_count"], len(first))
            self.assertEqual(list(self.genomi_home.glob("genomi-*/tmp*/rows.jsonl")), [])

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
        self.assertEqual(result["evidence_envelope"]["finding_state"], "evidence_present")
        self.assertFalse(result["evidence_envelope"]["query_scope"]["overlaps_only"])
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

    def test_malformed_sample_alt_cannot_supply_an_exact_link(self):
        sample = vcf(self.genomi_home / "bad.vcf", "1 100 . A G,? . PASS . GT 0/1")
        self.tool("genomi.parse_source", source=sample["path"], genome_build="GRCh38", auto_reference_fasta=False)
        _, rows = self.panel("chrom\tpos\n1\t100\n")
        self.assertEqual(rows[0]["records"][0]["alts"], ["G", "?"])
        result = self.panel("chrom\tpos\tref\talt\n1\t100\tA\tG\n", error=True)
        self.assertEqual(result["error"], "needs_input")

    def test_reject_malformed_event_spans_for_both_sides_of_the_join(self):
        for info in ("END=115;END=100", "END=100,101", "END=oops", "END=95", "SVLEN=-abc"):
            with self.subTest(info=info):
                text = VCF + f"1\t96\t.\tA\t<DEL>\t.\tPASS\t{info}\n"
                self.assertEqual(self.panel(text, error=True)["error"], "needs_input")
                src = vcf(self.genomi_home / "bad.vcf", f"1 96 . A <DEL> . PASS {info} GT 0/1")
                error = self.tool(
                    "genomi.parse_source", error=True, source=src["path"], genome_build="GRCh38",
                    auto_reference_fasta=False,
                )
                self.assertEqual(error["error"], "needs_input")
        src = vcf(self.genomi_home / "overflow.vcf", "1 96 . A <NON_REF> . PASS . GT:LEN 0/0:2147483647")
        error = self.tool(
            "genomi.parse_source", error=True, source=src["path"], genome_build="GRCh38", auto_reference_fasta=False,
        )
        self.assertEqual(error["error"], "needs_input")
        _, rows = self.panel(VCF + "1\t96\t.\tA\t<DEL>\t.\tPASS\tEND=.;SVLEN=-4\n")
        self.assertEqual(rows[0]["end"], 100)

    def test_mapped_hash_header_and_missing_endpoint(self):
        header = "#chr\tstart\tstop\n"
        text = header + "1\t100\t100\n1\t110\t.\n1\t120\tNA\n1\t130\t\n"
        result, rows = self.panel(text, columns={"chrom": "#chr", "pos": "start", "end": "stop"})
        self.assertEqual(result["unplaced_sites"], 3)
        self.assertEqual(rows[0]["site"]["#chr"], "1")
        self.assertTrue(all(r["reason"] == "missing_coordinates" for r in rows[1:]))

    def test_known_assembly_declarations_apply_to_the_selected_columns_and_mask(self):
        table = "chrom\tpos\n1\t100\n"
        _, matched = self.panel("##assembly=GRCh38.p14\n" + table)
        self.assertEqual(matched[0]["site"]["pos"], "100")
        for meta in ("##assembly=GRCh37.p13", "# genome_build = GRCh37", "#genome build: hg19", "##assembly=GRCh36", "##reference=hg18"):
            with self.subTest(meta=meta):
                self.assertIn(self.panel(meta + "\n" + table, error=True)["error"], {"needs_input", "out_of_scope_for_input"})
        hm = "chr_name\tHM_CHR\tHM_POS\n1\t2\t100\n"
        mismatch = self.panel(
            "#genome_build=GRCh38\n#HmPOS_build=GRCh37\n" + hm, error=True, columns={"chrom": "HM_CHR", "pos": "HM_POS"}
        )
        self.assertEqual(mismatch["error"], "out_of_scope_for_input")
        mixed = self.panel(hm, error=True, columns={"chrom": "chr_name", "pos": "HM_POS"})
        self.assertEqual(mixed["error"], "needs_input")
        bed = self.genomi_home / "other.bed"
        for line in ("#genome_build=GRCh37", 'track name=test db="hg19"'):
            bed.write_text(f"{line}\n1\t99\t100\n")
            mask = {"bed": str(bed), "genome_build": "hg38"}
            self.assertEqual(self.panel(table, error=True, mask=mask)["error"], "out_of_scope_for_input")
            other = self.tool("active_genome_index.query_records", error=True, regions=["1:100"], mask=mask)
            self.assertEqual(other["error"], "out_of_scope_for_input")

    def test_require_one_table_stream(self):
        with zipfile.ZipFile(self.sites, "w") as archive:
            for name in ("one", "two"):
                archive.writestr(name + ".tsv", "chrom\tpos\n1\t100\n")
        self.assertEqual(self.tool(JOIN, error=True, **self.options)["error"], "needs_input")
        self.assertFalse(self.output.exists())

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
