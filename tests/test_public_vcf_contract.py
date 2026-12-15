"""Offline public GIAB v4.2.1 and 1000 Genomes Phase 3 regressions."""

from genomi.active_genome_index.active_genome_index import ActiveGenomeIndexNeed
from genomi.capabilities.ancestry.overlap import collect_sample_genotypes
from genomi.operations.registry.agi_access import open_agi
from tests import test_evidence_updates as fx
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

# HG002 GRCh38. Retain only the fields needed for genotype interpretation.
VCF = """##fileformat=VCFv4.2
##reference=GRCh38
##contig=<ID=chr19,length=58617616>
#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tHG002
chr19\t44000033\t.\tA\tATG\t50\tPASS\t.\tGT:DP:GQ\t1/1:938:409
chr19\t44000047\t.\tA\tG\t50\tPASS\t.\tGT:DP:GQ\t1/1:897:423
chr19\t44001764\t.\tTAA\tT\t50\tPASS\t.\tGT:DP:GQ\t1/1:930:382
chr19\t44161039\t.\tGTT\tGT,G\t50\tPASS\t.\tGT:DP:GQ\t2/1:435:264
"""


class PublicCallTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        path = self.genomi_home / "public.vcf"
        path.write_text(VCF)
        self.tool("genomi.parse_source", source=str(path), genome_build="GRCh38")
        self.reader = open_agi(
            need=ActiveGenomeIndexNeed.REFERENCE, action="checking public benchmark"
        )

    def test_multiallelic_lookup_preserves_genotype_and_counts_each_alt(self):
        for alt in ("GT", "G"):
            result = self.tool(
                "variant.resolve", chrom="19", pos=44161039, ref="GTT", alt=alt
            )
            self.assertEqual(result["sample_context"]["matches"][0]["genotype"], "2/1")
            support = result["support_context"]["genotype_support"][0]
            self.assertEqual(support["sample_observation"]["alt_allele_count"], 1)
        self.assertEqual(self.reader.query_variant("19", 44161039, "GTT", "T"), [])

    def test_incompatible_reference_cannot_support_an_allele(self):
        for pos, alt in [(44000047, "G"), (44000033, "A")]:
            support = self.reader.resolve_locus_genotype("19", pos, "T", alt)
            self.assertEqual(support["support_status"], "unknown")
            self.assertEqual(
                support["site_observation"]["site_status"], "reference_mismatch"
            )
            result = self.tool("variant.resolve", chrom="19", pos=pos, ref="T", alt=alt)
            self.assertEqual(
                result["evidence_envelope"]["finding_state"], "not_assessed"
            )

    def test_deletion_assesses_only_its_anchor(self):
        sites = [("19", 44001764), ("19", 44001765)]
        anchor, interior = self.reader.dosage_for_variants(
            [
                dict(
                    variant_index=i,
                    chrom=chrom,
                    pos=pos,
                    effect_allele="T",
                    effect_weight=1,
                )
                for i, (chrom, pos) in enumerate(sites)
            ]
        )
        self.assertEqual(anchor["effect_allele_dosage"], 2)
        self.assertEqual(interior["status"], "missing")
        self.assertEqual(
            [r["state"] for r in self.reader.classify_site_calls(sites)],
            ["called", "overlapping_variant"],
        )

    def test_panel_requires_the_declared_reference(self):
        locus = {"chrom": "19", "pos": 44000047}
        markers = [
            dict(locus, marker_id="correct", ref="A", alt="G"),
            dict(locus, marker_id="reversed", ref="G", alt="A"),
        ]
        result = collect_sample_genotypes(
            self.reader, genome_build="GRCh38", panel={"markers": markers}
        )
        self.assertEqual(result["dosages"], {"correct": 2.0})
        self.assertEqual(result["missing_marker_ids"], ["reversed"])


class AlleleFollowupTests(McpTrajectoryMixin, fx.EvidenceUpdateTestCase):
    def test_quality_floor_applies_to_reference_calls_and_spans(self):
        path = self.genomi_home.parent / "quality.g.vcf"
        header = VCF.split("chr19\t44000033")[0]
        path.write_text(
            header
            + "chr19\t200\t.\tG\tT\t50\tPASS\t.\tGT:DP:GQ\t0/0:35:3\n"
            + "chr19\t300\t.\tA\t<NON_REF>\t50\tPASS\tEND=310\tGT:DP:GQ\t0/0:35:3\n"
        )
        self.parse(path)
        for pos, ref in [(200, "G"), (300, "A")]:
            result = self.tool("active_genome_index.classify_genotype_support", chrom="19", pos=pos, ref=ref, alt="T")
            self.assertEqual(result["support_status"], "weak")
            self.assertFalse(result["sample_observation"]["reference_call_supported"])
        for params, expected in [({}, False), ({"min_genotype_quality": 3}, True)]:
            result = self.tool("active_genome_index.classify_region_callability", region="19:300-310", **params)
            self.assertEqual(result["can_support_negative_or_reference_claim"], expected)
            self.assertEqual(result["quality_thresholds"]["min_genotype_quality"], params.get("min_genotype_quality", 20))

    def test_multiple_identifiers_match_complete_tokens_before_limit(self):
        source = self.genomi_home.parent / "identifiers.vcf"
        source.write_text(fx.GENOME.read_text().replace("rs900001000", "marker;rs123;rs456")
                          .replace("rs900002000", "rs123"))
        self.parse(source)
        reader = open_agi(need=ActiveGenomeIndexNeed.VARIANT, action="checking VCF identifiers")
        groups = reader.query_anchors(["rs456", "rs12", "rs123"], limit=1)
        self.assertEqual([[r["pos"] for r in group] for group in groups], [[1000], [], [1000]])
        self.assertEqual([r["pos"] for r in reader.query_rsid("rs123")], [1000, 2000])
        result = self.tool("variant.resolve", query="rs123 rs456")
        self.assertEqual([r["pos"] for r in result["sample_context"]["matches"]], [1000, 2000])
        rows = [r for batch in reader.iter_pass_variant_rsid_batches(batch_size=2) for r in batch.get("rs456", [])]
        self.assertEqual([(r["pos"], r["rsid"]) for r in rows], [(1000, "marker;rs123;rs456")])

    def test_batched_targets_keep_order_misses_and_independent_limits(self):
        self.parse(fx.GENOME)
        reader = open_agi(need=ActiveGenomeIndexNeed.VARIANT, action="checking mixed anchors")
        groups = reader.query_anchors(
            ["rs900003000", ("chr1", 1000), ("1", 1001), "rs900003000"], pass_only=True, limit=1
        )
        self.assertEqual([[r["pos"] for r in rows] for rows in groups], [[3000], [1000], [], [3000]])
        result = self.tool("variant.resolve", query="rs900003000 rs900001000")
        self.assertEqual(
            [(r["pos"], r["genotype"]) for r in result["sample_context"]["matches"]],
            [(3000, "1/1"), (1000, "0/1")],
        )

    def test_allele_followup_preserves_prior_evidence_across_contig_spellings(self):
        self.install_earlier_release()
        self.parse(fx.GENOME)
        self.tool("clinvar.match_variants")
        allele = dict(pos=1000, ref="A", alt="G")
        self.tool(
            "active_genome_index.classify_genotype_support", chrom="chr1", **allele
        )
        self.tool(
            "active_genome_index.classify_region_callability", region="chr1:1000-1000"
        )
        result = self.tool("variant.gather_allele_context", chrom="1", **allele)
        private = result["private_sample_context"]
        self.assertEqual(
            private["genotype_support"]["latest"]["support_status"], "supported"
        )
        self.assertEqual(private["region_callability"]["best"]["chrom"], "chr1")
        provenance = result["sample_observation"]["records"][0]["match_provenance"]
        self.assertEqual(provenance["agi_record"]["genotype"], "0/1")


class PublicOverlapTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def test_kg_phased_deletion_and_internal_snv_remain_distinct(self):
        # HG00096, chr22 v5a.20130502. See scripts/audit for extraction details.
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        path = self.genomi_home / "overlap.vcf"
        path.write_text(
            "##fileformat=VCFv4.1\n##reference=GRCh37\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tHG00096\n"
            "22\t16061250\trs60160543\tT\tA,C\t100\tPASS\t.\tGT\t2|2\n"
            "22\t19947294\tesv3647283\tTGAGCCTTTGGCCTTGAGCACTTCCCCATCCCCCATGGCTCTTGGCCGTTGGGGCCCAGTTGGCCGCA\tT\t100\tPASS\t.\tGT\t1|1\n"
            "22\t19947347\trs11912354\tG\tC\t100\tPASS\t.\tGT\t1|1\n"
        )
        self.tool("genomi.parse_source", source=str(path), genome_build="GRCh37")
        reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="reviewing public overlaps")
        self.assertEqual(reader.query_rsid("rs11912354")[0]["genotype"], "1|1")
        tri, conflict = reader.dosage_for_variants([
            dict(variant_index=i, chrom="22", pos=pos, effect_allele="C", effect_weight=1)
            for i, pos in enumerate((16061250, 19947347))
        ])
        self.assertEqual(tri["effect_allele_dosage"], 2)
        self.assertEqual((conflict["status"], conflict["reason"]), ("missing", "overlapping_variant"))
        result = self.tool("active_genome_index.classify_genotype_support",
                           chrom="22", pos=19947347, ref="G", alt="C")
        self.assertEqual(result["support_status"], "unknown")
        self.assertEqual(result["site_observation"]["site_status"], "complex_projection_unresolved")
        markers = [
            dict(chrom="22", marker_id=marker, pos=pos, ref=ref, alt="C")
            for marker, pos, ref in (
                ("rs60160543", 16061250, "T"),
                ("rs11912354", 19947347, "G"),
            )
        ]
        panel = collect_sample_genotypes(reader, genome_build="GRCh37", panel={"markers": markers})
        self.assertEqual(panel["dosages"], {"rs60160543": 2.0})
        self.assertEqual(panel["missing_marker_ids"], ["rs11912354"])
        self.assertEqual(panel["missing_marker_examples"][0]["detail"], [
            {"reason": "overlapping_variant", "basis": "covering_span", "pos": 19947294}
        ])
