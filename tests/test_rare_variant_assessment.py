"""Cross-check allele-specific triage, screening and AGI results on synthetic calls."""

from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation
from genomi.runtime import context
from tests.test_rare_variants import (
    ARRAY_HEADER,
    SINGLE,
    VARIANT_VCF,
    VCF_HEADER,
    RareVariantTestCase,
    _clinvar_row,
)

TRIAGE = "rare_variants.triage_candidates"
SCREEN = "rare_variants.screen_secondary_findings"


def _vcf(*rows: str) -> str:
    return VCF_HEADER + "".join(row.replace(" ", "\t") + "\n" for row in rows)


def _target(pos: int, gene: str = "MUTYH") -> str:
    return _clinvar_row("1", pos, pos, "A", "G", "Pathogenic", SINGLE, gene, "SO:0001583|missense_variant")


def _gene(screen: dict, gene: str) -> dict:
    return next(row for row in screen["genes"] if row["gene"] == gene)


class RareVariantAssessmentTests(RareVariantTestCase):
    def test_concordant_duplicates_choose_the_call_passing_both_floors(self):
        self._install_clinvar([_target(100), _target(200)])
        self._parse("replicates.vcf", _vcf(
            "1 100 . A G . PASS . GT:DP:GQ 0/1:80:8",
            "1 100 . A G . PASS . GT:DP:GQ 1/0:25:90",
            "1 200 . A G . PASS . GT:DP:GQ 1/0:25:90",
            "1 200 . A G . PASS . GT:DP:GQ 0/1:80:8",
        ))
        for floors, expected in [
            ({}, ("1/0", 25, 90)),
            ({"min_depth": 50, "min_genotype_quality": 8}, ("0/1", 80, 8)),
        ]:
            triage = call_operation(TRIAGE, floors)
            screen = call_operation(SCREEN, floors)
            self.assertEqual(len(triage["candidates"]), 2)
            coverage = triage["evidence_envelope"]["coverage"]
            self.assertEqual(coverage["variant_alleles_compared"], 4)
            self.assertEqual(coverage["variant_alleles_with_a_clinvar_record"], 4)
            self.assertEqual(coverage["distinct_alleles_with_a_clinvar_record"], 2)
            self.assertEqual(coverage["variant_alleles_without_a_clinvar_record_not_assessed"], 0)
            self.assertEqual(len(screen["findings"]), 2)
            for row in triage["candidates"] + screen["findings"]:
                genotype = row["genotype"]
                self.assertEqual(genotype["call_confidence"], "confident")
                self.assertEqual((genotype["genotype"], genotype["depth"], genotype["genotype_quality"]), expected)
            support = call_operation("active_genome_index.classify_genotype_support", {
                "chrom": "1", "pos": 100, "ref": "A", "alt": "G",
                "min_depth": floors.get("min_depth", 10), "min_gq": floors.get("min_genotype_quality", 20),
            })
            obs = support["sample_observation"]
            self.assertEqual((obs["genotype"], obs["depth"], obs["genotype_quality"]), expected)

    def test_unresolved_direct_observations_cannot_form_a_pair(self):
        self._install_clinvar([_target(pos) for pos in (100, 200, 300, 400, 500)])
        self._install_gene_libraries()
        self._parse("alleles.vcf", _vcf(
            "1 100 . A G . PASS . GT:DP:GQ 0/1:30:75",
            "1 199 . CAT C . PASS . GT:DP:GQ 0/1:30:75",
            "1 200 . A G . PASS . GT:DP:GQ 0/1:30:75",
            "1 300 . A G . PASS . GT:DP:GQ 1/1:30:75",
            # Below the screen's quality floors, still a conflicting passing GT.
            "1 300 . A G . PASS . GT:DP:GQ 0/0:2:5",
            "1 400 . A G . PASS . GT:DP:GQ 0/1:9:60",
            "1 500 . A G . PASS . GT:DP:GQ 0/1:30:.",
        ))
        triage = call_operation(TRIAGE, {})
        rows = {row["variant"]["pos"]: row for row in triage["candidates"]}
        self.assertEqual(rows[100]["inheritance_fit"]["state"], "single_copy_in_recessive_gene")
        self.assertEqual(rows[300]["genotype"]["observed_genotypes"], ["A/A", "G/G"])
        self.assertEqual(rows[300]["genotype"]["genotype"], "1/1")
        for pos, issue, confidence in [
            (200, "overlapping_variant", "unresolved"),
            (300, "conflicting_calls_at_position", "unresolved"),
            (400, "low_depth", "low_quality"),
            (500, "missing_genotype_quality", "quality_not_reported"),
        ]:
            with self.subTest(pos=pos):
                row = rows[pos]
                self.assertEqual(row["genotype"]["call_confidence"], confidence)
                self.assertEqual(row["genotype"]["issue"], issue)
                self.assertEqual(row["genotype"]["zygosity"], "unresolved")
                self.assertEqual(row["inheritance_fit"]["state"], "zygosity_unresolved")
                self.assertEqual(row["clinvar"]["classification"], "pathogenic_or_likely_pathogenic")
                support = call_operation("active_genome_index.classify_genotype_support", {
                    "chrom": "1", "pos": pos, "ref": "A", "alt": "G",
                })
                self.assertIn(support["support_status"], ("unknown", "weak"))
        screen = call_operation(SCREEN, {})
        self.assertEqual(_gene(screen, "MUTYH")["assessed_variant_count"], 1)
        self.assertEqual(len(screen["unresolved_matches"]), 4)
        only, = screen["findings"]
        self.assertEqual(only["screen_copy_fit"], "single_copy_below_requirement")
        self.assertEqual(only["genotype"], rows[100]["genotype"])

        relaxed = call_operation(TRIAGE, {"min_depth": 9})
        eligible = {row["variant"]["pos"]: row for row in relaxed["candidates"]}
        self.assertEqual(eligible[100]["inheritance_fit"]["other_rows_in_gene"], ["1-400-A-G"])
        self.assertEqual(eligible[400]["inheritance_fit"]["other_rows_in_gene"], ["1-100-A-G"])
        paired = call_operation(SCREEN, {"min_depth": 9})
        self.assertEqual([row["screen_copy_fit"] for row in paired["findings"]],
                         ["two_variants_in_gene_phase_unknown"] * 2)

    def test_explicit_reference_mismatch_cannot_assess_an_snv(self):
        self._install_clinvar([_target(pos) for pos in (100, 200, 300, 400, 500)])
        self._parse("anchors.g.vcf", _vcf(
            "1 100 . C T . PASS . GT:DP:GQ 0/1:32:80",
            "1 200 . C G . PASS . GT:DP:GQ 0/0:32:80",
            "1 300 . A C . PASS . GT:DP:GQ 0/1:32:80",
            "1 400 . A G . PASS . GT:DP:GQ 0/0:32:80",
            "1 480 . C <NON_REF> . PASS END=510 GT:DP:GQ 0/0:32:80",
        ))
        screen = call_operation(SCREEN, {})
        gene = _gene(screen, "MUTYH")
        self.assertEqual(gene["assessed_variant_count"], 3)
        self.assertEqual(gene["not_assessed_reasons"], {"reference_mismatch": 2})
        self.assertEqual(gene["screen_state"], "none_observed_some_listed_variants_not_assessed")

    def test_only_compatible_array_probes_can_assess_an_snv(self):
        self._install_clinvar([_target(pos) for pos in (100, 200, 300, 400, 500)], build="GRCh37")
        self._parse("array_23andme.txt", ARRAY_HEADER + (
            "rs1\t1\t100\tID\n"
            "rs2\t1\t200\tCC\n"
            "rs3\t1\t300\tCG\n"
            "rs4\t1\t400\tAA\n"
            "rs5\t1\t500\tAG\n"
        ), build="GRCh37")
        screen = call_operation(SCREEN, {})
        gene = _gene(screen, "MUTYH")
        self.assertEqual(gene["assessed_variant_count"], 2)
        self.assertEqual(gene["not_assessed_reasons"], {"array_does_not_assay_this_allele": 3})
        only, = screen["findings"]
        self.assertEqual(only["row_id"], "MUTYH:1-500-A-G")
        self.assertEqual(only["screen_copy_fit"], "single_copy_below_requirement")
        triage = call_operation(TRIAGE, {})
        coverage = triage["evidence_envelope"]["coverage"]
        self.assertEqual(coverage["array_genotypes_read"], 5)
        self.assertEqual(coverage["array_alleles_compared"], 6)
        candidates = {r["row_id"]: r for r in triage["candidates"]}
        self.assertEqual(candidates["1-300-A-G"]["genotype"]["issue"], "array_does_not_assay_this_allele")
        self.assertEqual(candidates["1-500-A-G"]["inheritance_fit"]["state"],
                         "single_copy_gene_inheritance_not_available")

    def test_ploidy_and_alt_count_are_independent_of_the_reporting_rule(self):
        self._install_clinvar(
            [_target(100), _target(200), _target(300, "BRCA1"), _target(400, "BTD")], build="GRCh37",
        )
        for name, content in [
            ("copies.vcf", _vcf(
                "1 100 . A G . PASS . GT:DP:GQ 1:30:60",
                "1 200 . A G . PASS . GT:DP:GQ 0/1:30:60",
                "1 300 . A G . PASS . GT:DP:GQ 1:30:60",
                "1 400 . A G . PASS . GT:DP:GQ 1/1:30:60",
            )),
            ("copies_23andme.txt", ARRAY_HEADER + (
                "rs1\t1\t100\tG\nrs2\t1\t200\tAG\nrs3\t1\t300\tG\nrs4\t1\t400\tGG\n"
            )),
        ]:
            with self.subTest(name=name):
                self._parse(name, content, build="GRCh37")
                screen = call_operation(SCREEN, {})
                findings = {f["variant"]["pos"]: f for f in screen["findings"]}
                self.assertEqual(findings[100]["genotype"]["ploidy"], 1)
                self.assertEqual(findings[100]["genotype"]["alt_allele_count"], 1)
                self.assertEqual(findings[100]["screen_copy_fit"], "copy_requirement_unresolved_for_ploidy")
                self.assertEqual(findings[200]["screen_copy_fit"], "single_copy_below_requirement")
                self.assertEqual(findings[300]["screen_copy_fit"], "copy_requirement_met")
                self.assertEqual(findings[400]["screen_copy_fit"], "copy_requirement_met")
                self.assertEqual(_gene(screen, "MUTYH")["screen_state"], "listed_variant_observed_copy_fit_unresolved")
                counts = screen["evidence_envelope"]["observations"]
                self.assertEqual(counts["variants_meeting_copy_requirement"], 2)
                self.assertEqual(counts["single_copy_variants_below_requirement"], 1)
                self.assertEqual(counts["variants_with_unresolved_copy_requirement"], 1)

    def test_mixed_triploid_call_and_true_homozygote_are_distinct(self):
        self._install_clinvar([_target(pos) for pos in (100, 200, 300)])
        self._parse("triploid.vcf", _vcf(
            "1 100 . A C,G . PASS . GT:DP:GQ 1|2|2:36:88",
            "1 200 . A G . PASS . GT:DP:GQ 1/1/1:36:88",
            "1 300 . A G . PASS . GT:DP:GQ 1/1:36:88",
        ))
        triage = call_operation(TRIAGE, {})
        rows = {row["variant"]["pos"]: row for row in triage["candidates"]}
        for pos, ploidy, copies, zygosity, fit in [
            (100, 3, 2, "heterozygous", "non_diploid_call"),
            (200, 3, 3, "homozygous", "non_diploid_call"),
            (300, 2, 2, "homozygous", "two_copies_homozygous"),
        ]:
            genotype = rows[pos]["genotype"]
            self.assertEqual((genotype["ploidy"], genotype["alt_allele_count"], genotype["zygosity"]),
                             (ploidy, copies, zygosity))
            self.assertEqual(rows[pos]["inheritance_fit"]["state"], fit)
        screen = call_operation(SCREEN, {})
        self.assertEqual([f["screen_copy_fit"] for f in screen["findings"]],
                         ["copy_requirement_unresolved_for_ploidy"] * 2 + ["copy_requirement_met"])

    def test_followup_reuses_quality_phenotype_and_frequency_filters(self):
        self._install_clinvar()
        self._install_gene_libraries()
        self._parse("review.vcf", VARIANT_VCF)
        criteria = dict(hpo_ids=["HP:0002110"], max_population_frequency=0.003,
                        min_depth=6, min_genotype_quality=12)
        result = present_result(TRIAGE, call_operation(TRIAGE, {**criteria, "limit": 2}))
        envelope = result["evidence_envelope"]
        action = next(a for a in envelope["next_actions"] if a["action"] == "list_remaining_candidates")
        self.assertEqual(action["params"], {
            **criteria, "agi_id": context.active_agi_record()["agi_id"], "limit": envelope["observations"]["candidate_count"],
        })
        replayed = call_operation("genomi.invoke", {"tool": action["operation"], "params": action["params"]})
        self.assertEqual(replayed["candidates"], call_operation(TRIAGE, criteria)["candidates"])
        self.assertEqual(replayed["evidence_envelope"]["observations"]["candidates_beyond_limit"], 0)

    def test_common_pathogenic_match_retains_conflicting_calls(self):
        self._install_clinvar()
        self._parse("duplicates.vcf", _vcf(
            "6 26092913 . G A . PASS . GT:DP:GQ 0/1:30:60",
            "6 26092913 . G A . PASS . GT:DP:GQ 1/1:30:60",
        ))
        triage = call_operation(TRIAGE, {})
        common, = triage["pathogenic_assertions_above_frequency_threshold"]
        self.assertEqual(common["genotype"]["observed_genotypes"], ["A/A", "A/G"])
        self.assertEqual(common["genotype"]["call_confidence"], "unresolved")
        self.assertEqual(common["rarity"]["state"], "at_or_above_frequency_threshold")

    def test_truncated_locus_retains_the_match_without_claiming_copy_count(self):
        self._install_clinvar([_target(100)])
        self._parse("dense.vcf", _vcf(*(["1 100 . A G . PASS . GT:DP:GQ 0/1:30:80"] * 501)))
        triage = call_operation(TRIAGE, {})
        row, = triage["candidates"]
        self.assertEqual(row["genotype"]["issue"], "locus_records_truncated")
        self.assertEqual(row["genotype"]["genotype"], "0/1")
        self.assertEqual(row["inheritance_fit"]["state"], "zygosity_unresolved")
        screen = call_operation(SCREEN, {})
        self.assertEqual(_gene(screen, "MUTYH")["not_assessed_reasons"], {"locus_records_truncated": 1})
        only, = screen["unresolved_matches"]
        self.assertEqual(only["reason"], "locus_records_truncated")

    def test_large_partner_set_is_counted_before_display_limits(self):
        positions = range(101, 132)
        self._install_clinvar([_target(pos) for pos in positions])
        self._parse("panel.vcf", _vcf(*(f"1 {pos} . A G . PASS . GT:DP:GQ 0/1:30:80" for pos in positions)))
        triage = call_operation(TRIAGE, {"limit": 1})
        row, = triage["candidates"]
        fit = row["inheritance_fit"]
        self.assertEqual(fit["other_row_count"], 30)
        self.assertEqual(len(fit["other_rows_in_gene"]), 20)
        self.assertTrue(set(fit["other_rows_in_gene"]) <= {f"1-{pos}-A-G" for pos in range(102, 132)})
        self.assertEqual(triage["evidence_envelope"]["observations"]["candidate_count"], 31)
