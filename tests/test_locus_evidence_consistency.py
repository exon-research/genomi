"""Personal evidence must remain interpretable across queries and releases."""

from tests import test_evidence_updates as fixture
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


class CoordinateSupportTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        vcf = self.genomi_home / "projection.g.vcf"
        vcf.write_text(
            "##fileformat=VCFv4.3\n##reference=GRCh38\n##contig=<ID=3,length=50000>\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            + "".join(
                f"3\t{pos}\t.\tGCT\tGACT,GAT,G,<NON_REF>\t.\tPASS\t.\tGT:DP:GQ\t{gt}\n"
                for pos, gt in [(100, "0/1:28:65"), (200, "0/2:28:65"), (300, "0/3:28:65"),
                                (400, "0/2:.:60"), (500, "0/2:35:."), (600, "0/2:35:60")]
            )
        )
        self.tool("genomi.parse_source", source=str(vcf), genome_build="GRCh38")

    def test_offsets_are_valid_only_when_the_called_alleles_have_a_base_mapping(self):
        for pos, alt, status, copies in (
            (101, "A", "unknown", None), (102, "C", "unknown", None),
            (201, "A", "supported", 1), (302, "-", "supported", 1),
            (402, "A", "unknown", 0), (502, "A", "unknown", 0), (602, "A", "not_observed", 0),
        ):
            with self.subTest(pos=pos):
                support = self.tool(
                    "active_genome_index.classify_genotype_support",
                    chrom="3", pos=pos, ref="C" if pos % 100 == 1 else "T", alt=alt,
                )
                self.assertEqual(support["support_status"], status)
                obs = support["sample_observation"]
                self.assertEqual(obs["alt_allele_count"], copies)
                self.assertEqual(obs["reference_call_supported"], pos == 602)
                if status == "unknown":
                    self.assertEqual(support["accepted_report_evidence_classes"], [])

    def test_distinct_records_with_the_same_genotype_keep_their_phase_and_depth(self):
        vcf = self.genomi_home / "phase.vcf"
        vcf.write_text(
            "##fileformat=VCFv4.3\n##reference=GRCh38\n##contig=<ID=3,length=50000>\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            "3\t615\trs93;rs97\tG\tA\t.\tPASS\t.\tGT:PS:AD\t0|1:201:12,17\n"
            "3\t615\trs93;rs97\tG\tA\t.\tPASS\t.\tGT:PS:AD\t0|1:310:20,14\n"
        )
        self.tool("genomi.parse_source", source=str(vcf), genome_build="GRCh38")
        for query in ({"region": "chr3:615-616"}, {"rsid": "rs97"}, {"query": "rs93 rs97"}):
            with self.subTest(query=query):
                records = self.tool("variant.resolve", **query)["sample_context"]["matches"]
                self.assertEqual(
                    [(r["sample"]["PS"], r["sample"]["AD"]) for r in records],
                    [("201", "12,17"), ("310", "20,14")],
                )

    def test_eligible_duplicate_is_retained_in_either_order(self):
        for i, values in enumerate((("60:2", "21:50"), ("21:50", "60:2"))):
            vcf = self.genomi_home / f"duplicates-{i}.vcf"
            vcf.write_text(
                "##fileformat=VCFv4.3\n##reference=GRCh38\n##contig=<ID=3,length=50000>\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
                + "".join(f"3\t615\t.\tG\tA\t.\tPASS\t.\tGT:DP:GQ\t0/1:{value}\n" for value in values)
            )
            self.tool("genomi.parse_source", source=str(vcf), genome_build="GRCh38")
            query = dict(chrom="3", pos=615, ref="G", alt="A")
            result = self.tool("active_genome_index.classify_genotype_support", **query)
            self.assertEqual(result["support_status"], "supported")
            self.assertEqual(result["sample_observation"]["depth"], 21)
            stricter = self.tool("active_genome_index.classify_genotype_support", min_depth=25, **query)
            self.assertEqual(stricter["support_status"], "weak")

    def test_an_attempted_lookup_does_not_supply_a_genotype(self):
        for pos, expected in ((101, "complex_projection_unresolved"), (901, "not_represented")):
            with self.subTest(pos=pos):
                data = self.tool("variant.resolve", chrom="3", pos=pos, ref="C", alt="A")
                (assessment,) = data["support_context"]["genotype_support"]
                self.assertEqual(assessment["site_observation"]["site_status"], expected)
                self.assertFalse(data["target_inventory"]["has_genotype_support"])
                self.assertEqual(data["evidence_envelope"]["finding_state"], "not_assessed")
                self.assertFalse(data["evidence_envelope"]["negative_inference"]["allowed"])


class ComparisonEvidenceTests(McpTrajectoryMixin, fixture.EvidenceUpdateTestCase):
    def setUp(self):
        super().setUp()
        self.install_earlier_release()

    def refresh(self, genome):
        self.parse(genome)
        self.tool(fixture.RECORD)
        self.install_later_release()

    def test_overlap_assessment_matches_an_independent_locus_query(self):
        sample = self.genomi_home / "deletion.vcf"
        sample.write_text(fixture.GENOME.read_text().replace(
            "1\t1000\t", "1\t998\t.\tGTA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:60:99\n1\t1000\t"
        ))
        self.refresh(sample)
        data = self.tool(fixture.COMPARE)
        by_pos = {r["pos"]: r for r in data["reclassified"]}
        self.assertEqual(by_pos[2000]["support_status"], "supported")
        site = self.tool("active_genome_index.classify_genotype_support", chrom="1", pos=1000, ref="A", alt="G")
        self.assertEqual(site["support_status"], "unknown")
        self.assertEqual(by_pos[1000]["support_status"], site["support_status"])
        self.assertEqual(by_pos[1000]["site_status"], site["sample_observation"]["site_status"])
        self.assertIsNone(by_pos[1000].get("alt_allele_count"))

    def test_following_the_next_page_preserves_quality_policy(self):
        self.refresh(fixture.GENOME)
        policy = {"min_depth": 41, "min_genotype_quality": 71}
        page = self.tool(fixture.COMPARE, limit=1, **policy)
        self.assertEqual(page["reclassified"][0]["support_status"], "weak")
        action = page["evidence_envelope"]["next_actions"][0]
        follow = self.tool(action["operation"], **action["params"])
        self.assertEqual(follow["current_call_thresholds"], policy)
        self.assertEqual(follow["reclassified"][0]["support_status"], "weak")
        for key in policy:
            with self.subTest(key=key):
                bad = self.tool(fixture.COMPARE, error=True, **{**action["params"], key: 25})
                self.assertTrue(bad.get("error") or bad.get("status"))
