"""Compare the same synthetic VCF calls across ingestion, support and dosage."""

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    append_reference_pass,
    create_active_genome_index,
    open_reader,
    preflight,
)
from genomi.active_genome_index.vcf import sample_metrics
from genomi.interfaces.presentation import present_result
from genomi.operations.registry.agi_access import open_agi
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

VALID = [
    ("c,g", "/2|1"),
    ("C,<NON_REF>", "0|1"),
    ("C,G", "2"),
    ("G", "0"),
    ("C,G", "02|01/0"),
    ("C,G", "00/0"),
]
INVALID = [
    ("C,G", "0/3"),
    ("C,G", "-1/0"),
    ("C,G", "1/9"),
    ("C,G", "1//0"),
    ("C,G", "0/./1"),
    ("C,G", "1/"),
    ("C,G", "+1/0"),
    ("C,,G,T", "3"),
    ("C,<NON_REF>", "0/2"),
    ("<*>", "1"),
    (".", "0/1"),
]


def score(pos, alt):
    return dict(
        chrom="8", pos=pos, variant_index=pos, effect_allele=alt, effect_weight=1
    )


class GenotypeIntegrityTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        self.path = self.genomi_home / "calls.vcf"
        self.path.write_text(
            "##fileformat=VCFv4.5\n##reference=GRCh38\n##contig=<ID=chr8,length=50000>\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            + "".join(
                f"chr8\t{i * 100}\trs{i}\ta\t{alt}\t.\tPASS\t.\tGT:DP:GQ\t{gt}:30:90\n"
                for i, (alt, gt) in enumerate(VALID + INVALID, 1)
            )
        )

    def parse(self):
        self.tool("genomi.parse_source", source=str(self.path), genome_build="GRCh38")
        return open_agi(
            need=ActiveGenomeIndexNeed.REFERENCE, action="checking sample genotypes"
        )

    def test_unresolved_calls_cannot_supply_dosage_or_reference_support(self):
        reader = self.parse()
        summary = self.tool("active_genome_index.classify_callset_qc")["summary"]
        self.assertEqual(summary["no_call_records"], len(INVALID))
        self.assertEqual(summary["reference_records"], 2)
        self.assertEqual(summary["variant_records"], 4)
        sites = [
            ("8", 100 * i) for i in range(len(VALID) + 1, len(VALID + INVALID) + 1)
        ]
        states = reader.classify_site_calls(sites)
        doses = reader.dosage_for_variants([score(pos, "C") for _, pos in sites])
        for (chrom, pos), state, dose, (_, gt) in zip(
            sites, states, doses, INVALID, strict=True
        ):
            with self.subTest(gt=gt):
                self.assertEqual(state["state"], "no_call")
                self.assertEqual(dose["status"], "missing")
                support = reader.resolve_locus_genotype(chrom, pos, "A", "C")
                self.assertEqual(support["support_status"], "no_call")
                obs = support["sample_observation"]
                self.assertEqual(obs["genotype"], gt)
                self.assertIsNone(obs["alt_allele_count"])
                self.assertFalse(obs["reference_call_supported"])
                self.assertEqual(support["accepted_report_evidence_classes"], [])

    def test_lookup_preserves_copy_order_phase_ploidy_and_case(self):
        reader = self.parse()
        for pos, gt, bases, alt, zygosity in [
            (100, "/2|1", "/G|C", "G", "heterozygous"),
            (200, "0|1", "A|C", "C", "heterozygous"),
            (300, "2", "G", "G", "haploid_alternate"),
            (500, "02|01/0", "G|C/A", "C", "heterozygous"),
        ]:
            with self.subTest(gt=gt):
                result = self.tool(
                    "variant.resolve", chrom="8", pos=pos, ref="A", alt=alt
                )
                self.assertEqual(result["sample_context"]["matches"][0]["genotype"], gt)
                support = result["support_context"]["genotype_support"][0]
                self.assertEqual(support["support_status"], "supported")
                obs = support["sample_observation"]
                self.assertEqual(obs["observed_genotype"], bases)
                self.assertEqual(obs["alt_allele_count"], 1)
                self.assertEqual(obs["zygosity"], zygosity)
                (dose,) = reader.dosage_for_variants([score(pos, alt)])
                self.assertEqual(dose["effect_allele_dosage"], 1)
        other = reader.resolve_locus_genotype("8", 300, "A", "C")
        self.assertEqual(other["support_status"], "not_observed")
        self.assertFalse(other["sample_observation"]["reference_call_supported"])
        ref = reader.resolve_locus_genotype("8", 400, "A", "G")
        self.assertEqual(ref["site_observation"]["site_status"], "haploid_reference")

    def test_preflight_and_two_phase_import_agree(self):
        summary = preflight(self.path)["scan_summary"]
        for workers in (1, 2):
            with self.subTest(workers=workers):
                path = self.genomi_home / str(workers) / "test.sqlite"
                build = create_active_genome_index(
                    self.path, path, defer_reference=True, parallel_workers=workers
                )
                for key in ("no_call_records", "reference_records", "variant_records"):
                    self.assertEqual(build["stats"][key], summary[key])
                append_reference_pass(path)
                reader = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)
                calls = reader.classify_site_calls([("8", 100), ("8", 700)])
                self.assertEqual(
                    [item["state"] for item in calls], ["called", "no_call"]
                )

    def test_likelihood_quality_requires_a_valid_index_and_complete_vector(self):
        for gt in ("|0|1", "/1|0", "1/0"):
            self.assertEqual(
                sample_metrics("GT:PL", f"{gt}:75,0,90", allele_count=2), (gt, None, 75)
            )
        for sample in (
            "-99:75,0,90",
            "0/-99:75,0,90",
            "0/1:75,0",
            "0/1:75,-1,90",
            "2:75,0,90",
        ):
            self.assertIsNone(sample_metrics("GT:PL", sample, allele_count=2)[2])

    def test_local_path_redaction_is_scoped_to_genotype_syntax(self):
        record = {
            "genotype": "/tmp/file",
            "GT": "/1|2",
            "observed_genotype": "/A|G",
            "label": "/1|2",
        }
        result = present_result(
            "variant.resolve", {"sample_context": {"matches": [record]}}
        )
        self.assertEqual(
            result["sample_context"]["matches"],
            [{"GT": "/1|2", "observed_genotype": "/A|G"}],
        )

    def test_each_identified_reference_site_remains_queryable(self):
        with self.path.open("a") as handle:
            handle.write(
                "chr8\t2000\trs2000\tA\tC\t.\tPASS\t.\tGT:DP:GQ\t0/0:33:65\n"
                "chr8\t2001\trs2001\tG\tT\t.\tPASS\t.\tGT:DP:GQ\t0/0:36:67\n"
            )
        reader = self.parse()
        (second,) = reader.query_rsid("rs2001")
        self.assertEqual(
            (second["pos"], second["ref"], second["depth"]), (2001, "G", 36)
        )
        support = reader.resolve_locus_genotype("8", 2001, "G", "T")
        self.assertTrue(support["sample_observation"]["reference_call_supported"])

    def test_no_call_splits_overlapping_reference_coverage(self):
        with self.path.open("a") as handle:
            handle.write(
                "chr8\t2000\t.\tA\t<NON_REF>\t.\tPASS\tEND=2004\tGT:DP:GQ\t0:33:65\n"
                "chr8\t2002\t.\tC\tG\t.\tPASS\t.\tGT:DP:GQ\t1/3:36:67\n"
            )
        reader = self.parse()
        sites = [("8", pos) for pos in (2000, 2002, 2004)]
        self.assertEqual(
            [row["state"] for row in reader.classify_site_calls(sites)],
            ["called", "no_call", "called"],
        )
        terms = reader.dosage_for_variants(
            [
                dict(score(pos, "G"), other_allele=base, reference_allele=base)
                for (_, pos), base in zip(sites, "ACA", strict=True)
            ]
        )
        self.assertEqual(terms[0]["match_type"], "reference_haploid_inferred")
        self.assertEqual(terms[1]["status"], "missing")
        self.assertEqual(terms[2]["ploidy"], 1)
        region = self.tool(
            "active_genome_index.classify_region_callability", region="8:2000-2004"
        )
        self.assertEqual(region["callability_status"], "partially_callable")
        self.assertEqual(region["covered_bases"], 4)
        self.assertEqual(reader.coverage("8", 2000, 2004)["covered_bases"], 4)
        self.assertEqual(
            region["segments"],
            [{"start": 2000, "end": 2001}, {"start": 2003, "end": 2004}],
        )

    def test_reference_conflicts_block_point_and_interval_claims(self):
        with self.path.open("a") as handle:
            for pos, ref, gt in [
                (2000, "A", "0/0"), (2000, "T", "0/0"),
                (2001, "A", "0"), (2001, "A", "0/0"),
                (2002, "A", "0/0"), (2002, "A", "0|0"),
                (2003, "A", "0/0"), (2003, "A", "0/1"),
            ]:
                handle.write(f"chr8\t{pos}\t.\t{ref}\tG\t.\tPASS\t.\tGT:DP:GQ\t{gt}:33:65\n")
        reader = self.parse()
        for pos in (2000, 2001, 2002, 2003):
            with self.subTest(pos=pos):
                good = pos == 2002
                point = reader.resolve_locus_genotype("8", pos, "A", "G")
                self.assertEqual(point["sample_observation"]["reference_call_supported"], good)
                region = self.tool("active_genome_index.classify_region_callability", region=f"8:{pos}-{pos}")
                self.assertEqual(region["can_support_negative_or_reference_claim"], good)
                self.assertEqual(region["covered_bases"], int(good))
                if not good:
                    self.assertFalse(region["evidence_envelope"]["negative_inference"]["allowed"])
                (interval,) = reader.classify_reference_intervals([("8", pos, pos)])
                self.assertEqual(interval["state"] == "called", good)
        self.assertEqual(reader.coverage("8", 2000, 2003)["segments"], [{"start": 2002, "end": 2002}])

    def test_ploidy_conflict_masks_only_the_intersection_of_blocks(self):
        with self.path.open("a") as handle:
            handle.write(
                "chr8\t2000\t.\tA\t<NON_REF>\t.\tPASS\tEND=2010\tGT:DP:GQ\t0/0:33:65\n"
                "chr8\t2003\t.\tC\t<NON_REF>\t.\tPASS\tEND=2006\tGT:DP:GQ\t0:33:65\n"
            )
        reader = self.parse()
        expected = [{"start": 2000, "end": 2002}, {"start": 2007, "end": 2010}]
        self.assertEqual(reader.coverage("8", 2000, 2010)["segments"], expected)
        points = [("8", p) for p in (2002, 2003, 2005, 2007)]
        for rows in (
            reader.classify_site_calls(points),
            reader.classify_reference_intervals([(c, p, p) for c, p in points]),
        ):
            self.assertEqual([r["state"] for r in rows], ["called", "conflicting_calls", "conflicting_calls", "called"])
        point = reader.resolve_locus_genotype("8", 2003, "C", "T")
        self.assertEqual(point["site_observation"]["site_status"], "conflicting_genotypes")

    def test_fasta_must_agree_with_block_anchors_before_use(self):
        with self.path.open("a") as handle:
            handle.write("chr8\t2000\t.\tA\t<NON_REF>\t.\tPASS\tEND=2010\tGT:DP:GQ\t0/0:33:65\n")
        reader = self.parse()
        self.path.unlink()
        for anchor in ("A", "C"):
            fasta = self.genomi_home / f"{anchor}.fa"
            fasta.write_text(">8\n" + "C" * 1999 + anchor + "C" * 10 + "\n")
            for indexed in (False, True):
                if indexed:
                    fasta.with_suffix(".fa.fai").write_text("8\t2010\t3\t2010\t2011\n")
                for pos, ref, origin in [(2000, "A", "record_ref"), (2005, "C", "reference_fasta")]:
                    with self.subTest(anchor=anchor, indexed=indexed, pos=pos):
                        point = reader.resolve_locus_genotype("8", pos, ref, "G", reference_fasta=fasta)
                        site = point["site_observation"]
                        if anchor == "A":
                            self.assertTrue(site["reference_call_supported"])
                            self.assertEqual(site["reference_base_source"], origin)
                        else:
                            self.assertEqual(site["site_status"], "reference_mismatch")
                            self.assertFalse(site["reference_call_supported"])
                            self.assertIsNone(site["alt_allele_count"])

    def test_supplied_reference_cannot_hide_conflicting_blocks_at_an_interior_site(self):
        with self.path.open("a") as handle:
            for pos, pairs in [
                (2000, [("A", "0/0"), ("C", "0/0")]),
                (2100, [("C", "0/0"), ("A", "0/0")]),
                (2200, [("A", "0/0"), ("A", "0")]),
                (2300, [("A", "0/0"), ("A", "0|0")]),
            ]:
                for ref, gt in pairs:
                    handle.write(f"chr8\t{pos}\t.\t{ref}\t<NON_REF>\t.\tPASS\tEND={pos+15}\tGT:DP:GQ\t{gt}:33:65\n")
        reader = self.parse()
        self.path.unlink()
        for ref in ("A", "AA"):
            terms = [
                dict(score(p, "G"), reference_allele=ref, other_allele=ref)
                for p in (2005, 2105, 2205, 2305)
            ]
            for term, dose in zip(terms, reader.dosage_for_variants(terms), strict=True):
                with self.subTest(pos=term["pos"], ref=ref):
                    self.assertEqual(reader.dosage_for_variants([term]), [dose])
                    if term["pos"] == 2305:
                        self.assertEqual(dose["effect_allele_dosage"], 0)
                    else:
                        self.assertEqual(dose["status"], "excluded")
                        self.assertEqual(dose["reason"], "conflicting_genotype_calls")

    def test_fasta_needs_one_matching_contig_even_after_all_bases_were_read(self):
        with self.path.open("a") as handle:
            handle.write("chr8\t2000\t.\tA\t<NON_REF>\t.\tPASS\tEND=2010\tGT:DP:GQ\t0/0:33:65\n")
        reader = self.parse()
        self.path.unlink()
        for first, last in [("8", "chr8"), ("chr8", "8"), ("8", "8"), ("8", "9")]:
            fasta = self.genomi_home / f"{first}-{last}.fa"
            data = ""
            rows = []
            for name, base in [(first, "A"), ("7", "C"), (last, "C")]:
                data += f">{name} description\n"
                rows.append(f"{name}\t2010\t{len(data)}\t2010\t2011\n")
                data += base * 2010 + "\n"
            fasta.write_text(data)
            for indexed in (False, True):
                if indexed:
                    fasta.with_suffix(".fa.fai").write_text("".join(rows))
                for pos in (2000, 2005):
                    with self.subTest(first=first, last=last, indexed=indexed, pos=pos):
                        point = reader.resolve_locus_genotype("8", pos, "A", "G", reference_fasta=fasta)
                        site = point["site_observation"]
                        self.assertEqual(site["reference_call_supported"], last == "9")
                        if last != "9":
                            self.assertEqual(site["site_status"], "reference_block_unresolved")
                            self.assertIsNone(site["alt_allele_count"])

    def test_dosage_withholds_filtered_contradictory_and_spanning_calls(self):
        with self.path.open("a") as handle:
            handle.write(
                "chr8\t2000\t.\tA\tG,T\t.\tPASS\t.\tGT\t0/1\n"
                "chr8\t2000\t.\tA\tG,T\t.\tPASS\t.\tGT\t2/2\n"
                "chr8\t2001\t.\tA\tG\t.\tPASS\t.\tGT:FT\t1/1:FAIL\n"
                "chr8\t2002\t.\tA\t<NON_REF>\t.\tPASS\tEND=2010\tGT:DP:GQ\t0/0:30:45\n"
                "chr8\t2004\t.\tAAA\tA\t.\tPASS\t.\tGT\t0/1\n"
            )
        terms = self.parse().dosage_for_variants([
            dict(score(pos, "G"), other_allele="A", reference_allele="A")
            for pos in (2000, 2001, 2005, 2007)
        ])
        self.assertEqual([term.get("reason") for term in terms[:3]],
                         ["conflicting_genotype_calls", "genotype_filter_fail", "overlapping_variant"])
        self.assertEqual(terms[3]["effect_allele_dosage"], 0)

    def test_alternate_must_differ_from_reference(self):
        self.parse()
        target = dict(chrom="8", pos=200, ref="A", alt="a")
        result = self.tool(
            "active_genome_index.classify_genotype_support", error=True, **target
        )
        self.assertEqual(result["status"], "invalid_params")
        result = self.tool("variant.resolve", error=True, **target)
        self.assertEqual(result["status"], "out_of_scope_for_input")
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")

    def test_long_reference_block_remains_visible_beyond_short_spans(self):
        with self.path.open("a") as handle:
            handle.write(
                "chr8\t2000\t.\tA\t<NON_REF>\t.\tPASS\tEND=3000\tGT:DP:GQ\t0/0:30:90\n"
            )
            for pos in range(2050, 2100, 5):
                handle.write(
                    f"chr8\t{pos}\t.\tAA\tA\t.\tPASS\t.\tGT:DP:GQ\t0/1:31:70\n"
                )
        reader = self.parse()
        (call,) = reader.classify_site_calls([("8", 2600)])
        self.assertEqual(call, {"state": "called", "record_kind": "reference_block"})

    def test_unresolved_genotypes_withhold_personal_evidence_at_the_headline(self):
        self.parse()
        for target in (dict(chrom="8", pos=700, ref="A", alt="C"), dict(rsid="rs7")):
            result = self.tool("variant.resolve", **target)
            self.assertEqual(
                result["evidence_envelope"]["finding_state"], "not_assessed"
            )
            self.assertFalse(
                result["evidence_envelope"]["negative_inference"]["allowed"]
            )
