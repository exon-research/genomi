from __future__ import annotations

import os
import tempfile
from pathlib import Path

from genomi.capabilities.health_markers import catalog, genotyping
from genomi.evidence import envelope as evidence_envelope
from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation
from genomi.operations.registry import clinvar_library_gap
from genomi.operations.registry.errors import OperationError
from genomi.operations.registry.handlers_health_markers import _agi_marker_build
from genomi.runtime.static_dependencies import infer_genome_build_from_vcf

from tests.support.runtime.genomi import GenomiRuntimeTestCase

VCF_HEADER = (
    "##fileformat=VCFv4.2\n"
    '##INFO=<ID=END,Number=1,Type=Integer,Description="End">\n'
    "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE1\n"
)


def _variant_row(
    chrom: str, pos: int, ref: str, alt: str, genotype: str, *, filters: str = "PASS", depth: int = 40, quality: int = 99
) -> str:
    return f"{chrom}\t{pos}\t.\t{ref}\t{alt}\t.\t{filters}\t.\tGT:DP:GQ\t{genotype}:{depth}:{quality}\n"


def _reference_block_row(chrom: str, start: int, end: int, ref: str, *, depth: int = 35, quality: int = 50) -> str:
    return f"{chrom}\t{start}\t.\t{ref}\t<NON_REF>\t.\tPASS\tEND={end}\tGT:DP:GQ\t0/0:{depth}:{quality}\n"


class HealthMarkerCatalogTests(GenomiRuntimeTestCase):
    def test_every_record_is_countable_and_cited_on_both_builds(self) -> None:
        for record in catalog.MARKER_RECORDS:
            with self.subTest(record=record["record_id"]):
                self.assertIn(record["domain"], catalog.DOMAIN_DEFINITIONS)
                self.assertEqual(set(record["locus"]), set(catalog.SUPPORTED_GENOME_BUILDS))
                alleles = {record["effect_allele"], record["other_allele"]}
                self.assertEqual(len(alleles), 2)
                for locus in record["locus"].values():
                    self.assertIn(locus["ref"], alleles)
                self.assertTrue(record["sources"])
                for source in record["sources"]:
                    self.assertRegex(source["identifier"], r"^(PMID:\d+|NBK\d+)$")
                self.assertTrue(record["established_caveats"])
                self.assertTrue(record["out_of_scope_claims"])

    def test_list_domains_declares_markers_and_what_the_screen_leaves_out(self) -> None:
        result = call_operation("health_markers.list_domains", {})

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual([domain["domain_id"] for domain in result["domains"]], list(catalog.DOMAIN_DEFINITIONS))
        listed_rsids = [marker["rsid"] for domain in result["domains"] for marker in domain["markers"]]
        self.assertEqual(listed_rsids, [record["rsid"] for record in catalog.MARKER_RECORDS])
        self.assertIn(
            {"scope": "rare_and_clinvar_classified_variants", "operation": "clinvar.scan_candidates"},
            result["not_covered_by_marker_screen"],
        )

    def test_filtered_catalog_cites_each_selected_marker_once_without_personal_evidence(self) -> None:
        for domain_id in catalog.DOMAIN_DEFINITIONS:
            with self.subTest(domain_id=domain_id):
                result = call_operation("health_markers.list_domains", {"domain_ids": [domain_id, domain_id]})
                self.assertEqual([domain["domain_id"] for domain in result["domains"]], [domain_id])
                expected = catalog.marker_records([domain_id])
                self.assertEqual([row["rsid"] for row in result["marker_evidence"]], [row["rsid"] for row in expected])
                for row, record in zip(result["marker_evidence"], expected, strict=True):
                    for field in ("sources", "effect_allele", "locus", "established_effect", "established_caveats"):
                        self.assertEqual(row[field], record[field])
                envelope = result["evidence_envelope"]
                self.assertEqual(envelope["query_scope"], {"domain_ids": [domain_id]})
                self.assertFalse(envelope["personal_context"]["uses_personal_dna"])
                self.assertFalse(envelope["negative_inference"]["allowed"])

    def test_catalog_refuses_a_mixed_scope_and_rejects_empty_or_private_selectors(self) -> None:
        result = call_operation("health_markers.list_domains", {"domain_ids": ["venous_thrombosis", "unknown"]})
        self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(result["unknown_domain_ids"], ["unknown"])
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
        for params in ({"domain_ids": []}, {"domain_ids": [None]}, {"agi_id": "other"}, {"agi_path": "other.sqlite"}):
            with self.subTest(params=params), self.assertRaises(OperationError) as raised:
                call_operation("health_markers.list_domains", params)
            self.assertEqual(raised.exception.code, "invalid_params")


class ApoeEpsilonCallTests(GenomiRuntimeTestCase):
    def _call(self, e4_copies: int | None, e2_copies: int | None) -> dict[str, object]:
        observations = {}
        if e4_copies is not None:
            observations["rs429358"] = {"call_state": "genotype_observed", "effect_allele_copies": e4_copies}
        if e2_copies is not None:
            observations["rs7412"] = {"call_state": "genotype_observed", "effect_allele_copies": e2_copies}
        return genotyping.apoe_epsilon_call(observations)

    def test_diplotypes_from_both_defining_markers(self) -> None:
        expected = {
            (0, 0): "ε3/ε3",
            (1, 0): "ε3/ε4",
            (2, 0): "ε4/ε4",
            (0, 1): "ε2/ε3",
            (0, 2): "ε2/ε2",
            (1, 1): "ε2/ε4",
        }
        for (e4_copies, e2_copies), diplotype in expected.items():
            with self.subTest(e4_copies=e4_copies, e2_copies=e2_copies):
                self.assertEqual(self._call(e4_copies, e2_copies)["diplotype"], diplotype)

    def test_two_copies_at_one_marker_settle_the_diplotype_alone(self) -> None:
        self.assertEqual(self._call(2, None)["diplotype"], "ε4/ε4")
        self.assertEqual(self._call(None, 2)["diplotype"], "ε2/ε2")

    def test_one_missing_marker_lists_the_diplotypes_still_possible(self) -> None:
        call = self._call(1, None)

        self.assertEqual(call["possible_diplotypes"], ["ε3/ε4", "ε2/ε4"])
        self.assertEqual(call["unresolved_reason"], "defining_marker_not_genotyped")
        self.assertEqual(self._call(None, 0)["possible_diplotypes"], ["ε3/ε3", "ε3/ε4", "ε4/ε4"])

    def test_copy_counts_that_need_the_e1_haplotype_are_unresolved(self) -> None:
        for e4_copies, e2_copies in ((2, 1), (1, 2), (2, 2)):
            with self.subTest(e4_copies=e4_copies, e2_copies=e2_copies):
                call = self._call(e4_copies, e2_copies)
                self.assertEqual(call["unresolved_reason"], "genotypes_require_e1_haplotype")
                self.assertIsNone(call["e4_copies"])
                self.assertIsNone(call["e2_copies"])

    def test_low_quality_genotype_does_not_feed_the_diplotype(self) -> None:
        call = genotyping.apoe_epsilon_call(
            {
                "rs429358": {"call_state": "low_quality_genotype", "effect_allele_copies": 2},
                "rs7412": {"call_state": "genotype_observed", "effect_allele_copies": 0},
            }
        )

        self.assertEqual(call["possible_diplotypes"], ["ε3/ε3", "ε3/ε4", "ε4/ε4"])

    def test_no_defining_marker_gives_no_diplotype(self) -> None:
        self.assertEqual(self._call(None, None)["unresolved_reason"], "defining_markers_not_genotyped")


class HealthMarkerScanTests(GenomiRuntimeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        previous = os.getcwd()
        os.chdir(self._tmp.name)
        self.addCleanup(os.chdir, previous)

    def _scan(self, name: str, text: str, *, genome_build: str, **params: object) -> dict[str, object]:
        source = Path(name)
        source.write_text(text, encoding="utf-8")
        parsed = call_operation("genomi.parse_source", {"source": str(source), "genome_build": genome_build})
        self.assertEqual(parsed["status"], "completed", parsed)
        return call_operation("health_markers.scan_markers", params)

    def _calls(self, result: dict[str, object]) -> dict[str, dict[str, object]]:
        return {call["rsid"]: call for call in result["marker_calls"]}

    def test_apoe_checks_linked_copies_before_assuming_e1_is_absent(self) -> None:
        header = VCF_HEADER.replace(
            "#CHROM", '##FORMAT=<ID=PS,Number=1,Type=Integer,Description="Phase set">\n#CHROM'
        )
        for i, (left, right, phase, diplotype) in enumerate([
            ("1|0", "0|1", "100", "ε2/ε4"),
            ("1|0", "1|0", "100", None),
            ("0|1", "0|1", "100", None),
            ("1|0", "1|0", "200", "ε2/ε4"),
            ("1|0", "1|0", ".", "ε2/ε4"),
            ("1|0", "1/0", "100", "ε2/ε4"),
        ]):
            with self.subTest(left=left, right=right, phase=phase):
                result = self._scan(
                    f"apoe{i}.vcf",
                    header
                    + f"19\t44908684\trs429358\tT\tC\t.\tPASS\t.\tGT:DP:GQ:PS\t{left}:40:40:100\n"
                    + f"19\t44908822\trs7412\tC\tT\t.\tPASS\t.\tGT:DP:GQ:PS\t{right}:40:40:{phase}\n",
                    genome_build="GRCh38", domain_ids=["alzheimer_disease_apoe"],
                )
                call = result["haplotype_calls"][0]
                self.assertEqual(call.get("diplotype"), diplotype)
                if diplotype is None:
                    self.assertEqual(call["unresolved_reason"], "genotypes_require_e1_haplotype")
                    self.assertEqual(call["effect_allele_phase"], "cis")
                    self.assertIsNone(call["e4_copies"])
                    self.assertIsNone(call["e2_copies"])
                    for marker in result["marker_calls"]:
                        self.assertEqual(marker["effect_allele_copies"], 1)
                elif phase == "100" and "|" in right:
                    self.assertEqual(call["effect_allele_phase"], "trans")

    def test_apoe_measurement_respects_linked_phase_across_duplicate_rows(self) -> None:
        result = self._scan(
            "duplicate.vcf",
            VCF_HEADER
            + "19\t44908684\trs429358\tT\tC\t.\tPASS\t.\tGT:DP:GQ:PS\t0|1:40:60:23\n"
            + "19\t44908684\trs429358\tT\tC\t.\tPASS\t.\tGT:DP:GQ:PS\t1|0:40:40:100\n"
            + "19\t44908822\trs7412\tC\tT\t.\tPASS\t.\tGT:DP:GQ:PS\t1|0:40:40:100\n",
            genome_build="GRCh38", domain_ids=["alzheimer_disease_apoe"],
        )
        self.assertEqual(result["haplotype_calls"][0]["effect_allele_phase"], "cis")
        related = call_operation("health_markers.relate_measurements", {
            "measurements": [{"analyte": "ldl_cholesterol", "date": "2025-01-01", "value": 100, "unit": "mg/dL"}],
        })
        self.assertEqual(related["genotypes"][0]["not_assessed_reason"], "genotypes_require_e1_haplotype")

    def test_quality_floors_apply_to_the_approved_sample_only_for_this_call(self):
        initial = self._scan(
            "marker.vcf", VCF_HEADER + _variant_row("19", 45411941, "T", "C", "0/1", depth=9, quality=19),
            genome_build="GRCh37",
        )
        self.assertEqual(self._calls(initial)["rs429358"]["call_state"], genotyping.LOW_QUALITY_GENOTYPE)
        for params, expected in [
            ({"min_depth": 9, "min_genotype_quality": 19}, genotyping.GENOTYPE_OBSERVED),
            ({"min_depth": 9}, genotyping.LOW_QUALITY_GENOTYPE),
            ({}, genotyping.LOW_QUALITY_GENOTYPE),
        ]:
            result = call_operation("health_markers.scan_markers", params)
            self.assertEqual(self._calls(result)["rs429358"]["call_state"], expected)
            self.assertEqual(result.get("research_parameters", {}), params)

    def test_scan_lists_the_lab_measurements_for_each_domain_with_a_genotype(self) -> None:
        result = self._scan(
            "genome_PGP_PUBLIC_v5_Full_20230726173828.txt",
            "# This data file generated by 23andMe at: Wed Jul 26 17:38:28 2023\n"
            "# We are using reference human assembly build 37 (also known as Annotation Release 104).\n"
            "# rsid\tchromosome\tposition\tgenotype\n"
            "rs1800562\t6\t26093141\tAG\n"
            "rs7903146\t10\t114758349\t--\n"
            "rs429358\t19\t45411941\tTT\n",
            genome_build="GRCh37",
        )

        self.assertEqual(
            result["clinical_measurements"],
            [
                {
                    "domain_id": "hfe_hemochromatosis",
                    "measurement": "serum_ferritin",
                    "label": "Serum ferritin",
                    "loinc": "2276-4",
                },
                {
                    "domain_id": "hfe_hemochromatosis",
                    "measurement": "transferrin_saturation",
                    "label": "Transferrin (iron) saturation",
                    "loinc": "2502-3",
                },
            ],
        )
        self.assertIn(
            "clinical_measurements_listed:relate_genotype_to_user_supplied_measurements",
            result["evidence_envelope"]["guidance"],
        )
        presented = present_result("health_markers.scan_markers", result)
        self.assertEqual(presented["clinical_measurements"], result["clinical_measurements"])
        domains = {row["domain_id"]: row for row in call_operation("health_markers.list_domains", {})["domains"]}
        self.assertEqual(
            [row["loinc"] for row in domains["type_2_diabetes_tcf7l2"]["clinical_measurements"]],
            ["4548-4", "1558-6"],
        )

    def test_array_genotypes_report_effect_allele_copies_and_apoe_diplotype(self) -> None:
        result = self._scan(
            "genome_PGP_PUBLIC_v5_Full_20230726173828.txt",
            "# This data file generated by 23andMe at: Wed Jul 26 17:38:28 2023\n"
            "# We are using reference human assembly build 37 (also known as Annotation Release 104).\n"
            "# rsid\tchromosome\tposition\tgenotype\n"
            "rs6025\t1\t169519049\tCT\n"
            "rs7903146\t10\t114758349\t--\n"
            "rs1799963\t11\t46761055\tGG\n"
            "rs429358\t19\t45411941\tCT\n"
            "rs7412\t19\t45412079\tCC\n"
            "rs1333049\t9\t22125503\tCC\n",
            genome_build="GRCh37",
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["genome_build"], "GRCh37")
        calls = self._calls(result)
        self.assertEqual(
            calls["rs6025"],
            {
                "rsid": "rs6025",
                "gene": "F5",
                "allele_name": "Factor V Leiden (p.Arg534Gln, legacy R506Q)",
                "condition": "Inherited venous thrombosis risk",
                "domain_id": "venous_thrombosis",
                "position": "1:169519049",
                "effect_allele": "T",
                "call_source": "consumer_array",
                "observed_genotype": "C/T",
                "call_state": "genotype_observed",
                "effect_allele_copies": 1,
            },
        )
        self.assertEqual(calls["rs1799963"]["effect_allele_copies"], 0)
        self.assertEqual(calls["rs1333049"]["effect_allele_copies"], 2)
        self.assertEqual(calls["rs7903146"]["call_state"], "no_call")
        self.assertEqual(calls["rs7903146"]["call_source"], "consumer_array")
        self.assertEqual(calls["rs28929474"]["call_state"], "not_covered")
        self.assertEqual(
            result["haplotype_calls"],
            [
                {
                    "domain_id": "alzheimer_disease_apoe",
                    "system": "apoe_epsilon",
                    "e4_copies": 1,
                    "e2_copies": 0,
                    "assumption": "rare_e1_haplotype_absent",
                    "diplotype": "ε3/ε4",
                }
            ],
        )
        evidence = {row["rsid"]: row for row in result["marker_evidence"]}
        self.assertEqual(set(evidence), {"rs6025", "rs1799963", "rs429358", "rs7412", "rs1333049"})
        self.assertEqual(evidence["rs6025"]["sources"][0]["identifier"], "NBK1368")
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "evidence_present")
        self.assertEqual(envelope["answer_readiness"], "scoped_answer_only")
        self.assertTrue(envelope["personal_context"]["uses_personal_dna"])
        self.assertEqual(
            envelope["observations"],
            {
                "marker_count": 12,
                "effect_allele_observed_marker_count": 3,
                "call_state_counts": {
                    "genotype_observed": 5,
                    "low_quality_genotype": 0,
                    "unexpected_alleles": 0,
                    "no_call": 1,
                    "not_covered": 6,
                },
            },
        )
        self.assertIn("marker_not_genotyped:do_not_report_as_effect_allele_absent", envelope["guidance"])

    def test_grch37_reference_allele_at_factor_v_is_counted_as_leiden(self) -> None:
        # GRCh37 carries the Leiden allele (T) as its reference base at rs6025:
        # a homozygous-alternate C/C call is the common genotype, and a
        # homozygous-reference block is two Leiden copies.
        common = self._calls(
            self._scan(
                "common.vcf",
                VCF_HEADER + _variant_row("1", 169519049, "T", "C", "1/1") + _variant_row("19", 45411941, "T", "C", "1/1"),
                genome_build="GRCh37",
            )
        )
        self.assertEqual(common["rs6025"]["observed_genotype"], "C/C")
        self.assertEqual(common["rs6025"]["effect_allele_copies"], 0)
        self.assertEqual(common["rs6025"]["call_source"], "variant_call")
        self.assertEqual(common["rs429358"]["effect_allele_copies"], 2)

        leiden = self._calls(
            self._scan(
                "leiden.g.vcf",
                VCF_HEADER + _reference_block_row("1", 169519049, 169519049, "T"),
                genome_build="GRCh37",
            )
        )
        self.assertEqual(leiden["rs6025"]["observed_genotype"], "T/T")
        self.assertEqual(leiden["rs6025"]["effect_allele_copies"], 2)
        self.assertEqual(leiden["rs6025"]["call_source"], "reference_block")

    def test_interior_of_a_reference_block_uses_the_curated_reference_base(self) -> None:
        result = self._scan(
            "blocks.g.vcf",
            VCF_HEADER
            + _reference_block_row("11", 46739000, 46740000, "A")
            + _reference_block_row("14", 94378000, 94379000, "A", depth=3, quality=5),
            genome_build="GRCh38",
        )

        calls = self._calls(result)
        self.assertEqual(calls["rs1799963"]["observed_genotype"], "G/G")
        self.assertEqual(calls["rs1799963"]["call_state"], "genotype_observed")
        self.assertEqual(calls["rs1799963"]["effect_allele_copies"], 0)
        self.assertEqual(calls["rs28929474"]["call_state"], "low_quality_genotype")
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_observed_in_consulted_scope")
        self.assertFalse(envelope["negative_inference"]["allowed"])
        self.assertIn("effect_allele_not_observed:state_per_marker_without_ruling_out_condition", envelope["guidance"])

    def test_site_absent_from_a_variant_only_callset_is_not_genotyped(self) -> None:
        result = self._scan(
            "sparse.vcf",
            VCF_HEADER + _variant_row("19", 44908684, "T", "C", "1/1"),
            genome_build="GRCh38",
            domain_ids=["alzheimer_disease_apoe", "venous_thrombosis", "venous_thrombosis"],
        )

        self.assertEqual([call["rsid"] for call in result["marker_calls"]], ["rs429358", "rs7412", "rs6025", "rs1799963"])
        calls = self._calls(result)
        self.assertEqual(calls["rs6025"], {**calls["rs6025"], "call_state": "not_covered"})
        self.assertEqual(calls["rs7412"]["call_state"], "not_covered")
        self.assertEqual(result["haplotype_calls"][0]["diplotype"], "ε4/ε4")
        self.assertEqual([row["rsid"] for row in result["marker_evidence"]], ["rs429358"])
        self.assertEqual(result["evidence_envelope"]["observations"]["call_state_counts"]["not_covered"], 3)

    def test_split_health_marker_requires_a_complete_diploid_observation(self):
        focal = _variant_row("1", 169549811, "C", "T", "0|1")
        for i, (gt, depth, expected) in enumerate([
            ("0|0", 40, "genotype_observed"), ("1|.", 40, "no_call"),
            ("1|0", 40, "unexpected_alleles"), ("1|0", 1, "unexpected_alleles"),
        ]):
            sibling = _variant_row("1", 169549811, "C", "G", gt, depth=depth)
            for order, rows in enumerate((focal + sibling, sibling + focal)):
                with self.subTest(gt=gt, depth=depth, order=order):
                    result = self._scan(
                        f"split{i}-{order}.vcf", VCF_HEADER + rows, genome_build="GRCh38", domain_ids=["venous_thrombosis"],
                    )
                    call = self._calls(result)["rs6025"]
                    self.assertEqual(call["call_state"], expected)
                    self.assertEqual(call.get("effect_allele_copies"), 1 if expected == "genotype_observed" else None)

    def test_unresolved_supplied_fasta_cannot_fall_back_to_the_marker_definition(self):
        reference = Path("duplicate.fa")
        reference.write_text(">11\nA\n>chr11\nA\n")
        result = self._scan(
            "block.vcf", VCF_HEADER + _reference_block_row("11", 46739000, 46740000, "A"),
            genome_build="GRCh38", domain_ids=["venous_thrombosis"], reference_fasta=str(reference.resolve()),
        )
        call = self._calls(result)["rs1799963"]
        self.assertEqual(call["call_state"], "no_call")
        self.assertIsNone(call.get("effect_allele_copies"))

    def test_grch38_heterozygous_factor_v_leiden(self) -> None:
        calls = self._calls(
            self._scan(
                "het.vcf",
                VCF_HEADER + _variant_row("1", 169549811, "C", "T", "0/1"),
                genome_build="GRCh38",
                domain_ids=["venous_thrombosis"],
            )
        )

        self.assertEqual(calls["rs6025"]["observed_genotype"], "C/T")
        self.assertEqual(calls["rs6025"]["effect_allele_copies"], 1)

    def test_calls_that_cannot_support_a_copy_count_are_typed(self) -> None:
        result = self._scan(
            "weak.vcf",
            VCF_HEADER
            + _variant_row("1", 169549811, "C", "T", "0/1", depth=2, quality=5)
            + _variant_row("6", 26092913, "G", "A", "0/1", filters="LowQual")
            + _variant_row("6", 26090951, "C", "CA", "0/1")
            + _variant_row("11", 46739505, "G", "C", "0/1")
            + _variant_row("19", 44908684, "T", "C", "1"),
            genome_build="GRCh38",
        )

        calls = self._calls(result)
        self.assertEqual(calls["rs6025"]["call_state"], "low_quality_genotype")
        self.assertEqual(calls["rs6025"]["effect_allele_copies"], 1)
        self.assertEqual(calls["rs6025"]["call_quality"], {"filter": "PASS", "depth": 2, "genotype_quality": 5})
        self.assertEqual(calls["rs1800562"]["call_state"], "low_quality_genotype")
        self.assertEqual(calls["rs1800562"]["call_quality"]["filter"], "LowQual")
        self.assertEqual(calls["rs1799945"]["call_state"], "unexpected_alleles")
        self.assertEqual(calls["rs1799963"]["call_state"], "unexpected_alleles")
        self.assertEqual(calls["rs1799963"]["observed_genotype"], "G/C")
        self.assertEqual(calls["rs429358"]["call_state"], "unexpected_alleles")
        self.assertEqual(result["coverage_state"], "data_returned")
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertEqual(envelope["observations"]["effect_allele_observed_marker_count"], 0)
        self.assertEqual(
            envelope["guidance"],
            [
                "low_quality_genotype:report_as_unconfirmed_and_recommend_clinical_test",
                "marker_not_genotyped:do_not_report_as_effect_allele_absent",
            ],
        )

    def test_presented_scan_keeps_every_marker_call_and_evidence_row(self) -> None:
        result = self._scan(
            "presented.vcf",
            VCF_HEADER + _variant_row("10", 112998590, "C", "T", "0/1"),
            genome_build="GRCh38",
        )

        presented = present_result("health_markers.scan_markers", result)

        self.assertEqual(presented["headline"], "health_markers.scan_markers: evidence_present · scoped_answer_only")
        self.assertEqual(len(presented["marker_calls"]), len(catalog.MARKER_RECORDS))
        calls = self._calls(presented)
        self.assertEqual(calls["rs7903146"]["observed_genotype"], "C/T")
        self.assertEqual(calls["rs7903146"]["effect_allele_copies"], 1)
        self.assertEqual(presented["marker_evidence"][0]["sources"][0]["identifier"], "PMID:16415884")

    def test_no_marker_in_the_genome_is_in_scope_empty(self) -> None:
        result = self._scan("elsewhere.vcf", VCF_HEADER + _variant_row("2", 1000, "A", "G", "0/1"), genome_build="GRCh38")

        self.assertEqual(result["coverage_state"], "in_scope_empty")
        self.assertEqual(result["marker_evidence"], [])
        self.assertEqual(result["evidence_envelope"]["observations"]["call_state_counts"]["not_covered"], 12)
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
        self.assertFalse(result["evidence_envelope"]["negative_inference"]["allowed"])

    def test_marker_alleles_at_the_other_builds_coordinates_flag_the_index_build(self) -> None:
        # GRCh37 coordinates in a file parsed as GRCh38.
        result = self._scan(
            "mislabelled.vcf",
            VCF_HEADER + _variant_row("10", 114758349, "C", "T", "1/1") + _variant_row("19", 45411941, "T", "C", "0/1"),
            genome_build="GRCh38",
        )

        self.assertEqual(result["coverage_state"], "in_scope_empty")
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertEqual(envelope["guidance"], ["genome_build_mismatch_suspected:reparse_source_with_other_genome_build"])
        self.assertEqual(
            envelope["observations"]["markers_read_at_other_build_coordinates"],
            {"genome_build": "GRCh37", "marker_count": 2},
        )
        self.assertEqual(
            envelope["next_actions"],
            [
                {
                    "action": "reparse_source_with_genome_build",
                    "operation": "genomi.parse_source",
                    "params": {"genome_build": "GRCh37", "force": True},
                }
            ],
        )

    def test_undeclared_domain_is_out_of_scope(self) -> None:
        result = self._scan(
            "any.vcf",
            VCF_HEADER + _variant_row("2", 1000, "A", "G", "0/1"),
            genome_build="GRCh38",
            domain_ids=["longevity"],
        )

        self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(result["unknown_domain_ids"], ["longevity"])
        self.assertEqual(result["declared_domain_ids"], list(catalog.DOMAIN_DEFINITIONS))

    def test_variant_lookup_defaults_to_the_parsed_genome_build(self) -> None:
        self._scan(
            "lookup.vcf",
            VCF_HEADER + _variant_row("1", 169519049, "T", "C", "1/1"),
            genome_build="GRCh37",
            domain_ids=["venous_thrombosis"],
        )

        result = call_operation("variant.resolve", {"chrom": "1", "pos": 169519049, "ref": "T", "alt": "C"})

        self.assertEqual(result["query"]["genome_build"], "GRCh37")
        defaults = {item["parameter"]: item["value"] for item in result["defaults_applied"]}
        self.assertEqual(defaults["genome_build"], "GRCh37")

    def test_rsid_lookup_without_coordinates_reports_the_unresolved_rsid(self) -> None:
        self._scan(
            "unlabelled.vcf",
            VCF_HEADER + _variant_row("1", 169549811, "C", "T", "0/1"),
            genome_build="GRCh38",
            domain_ids=["venous_thrombosis"],
        )

        result = call_operation("variant.resolve", {"rsid": "rs6025"})

        self.assertEqual(result["sample_context"]["matches"], [])
        self.assertIn(
            {"component": "rsid_coordinates", "state": "unresolved", "missing_inputs": ["chrom", "pos"], "rsids": ["rs6025"]},
            result["unanswered_answer_components"],
        )
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertEqual(envelope["answer_readiness"], "cannot_answer_yet")
        self.assertEqual(
            envelope["guidance"][0],
            "rsid_position_not_read:fetch_rsid_coordinates_then_read_the_genome_by_position",
        )
        self.assertEqual(
            envelope["next_actions"][0],
            {
                "action": "fetch_rsid_coordinates",
                "operation": "variant.fetch_rsid_coordinates",
                "params": {"rsid": "rs6025", "genome_build": "GRCh38"},
            },
        )

    def test_gathered_context_keeps_its_other_evidence_when_clinvar_is_missing(self) -> None:
        gathered = clinvar_library_gap.with_clinvar_library_state(
            {"query": {"gene": "APOE"}, "research_evidence": {"count": 1}},
            operation="variant.gather_gene_context",
            genome_build="hg19",
        )

        envelope = gathered["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "evidence_present")
        self.assertEqual(
            [(library["library"], library["state"]) for library in envelope["coverage"]["libraries"]],
            [("clinvar-grch37", "missing")],
        )
        self.assertIn(evidence_envelope.LIBRARY_NOT_INSTALLED_GUIDANCE, envelope["guidance"])

    def test_lookups_without_the_clinvar_library_say_the_library_is_missing(self) -> None:
        self._scan(
            "unlabelled.vcf",
            VCF_HEADER + _variant_row("1", 169549811, "C", "T", "0/1"),
            genome_build="GRCh38",
            domain_ids=["venous_thrombosis"],
        )
        install_clinvar = {
            "action": "install_library",
            "library": "clinvar-grch38",
            "install_command": "genomi install --libraries clinvar-grch38",
        }

        resolved = call_operation("variant.resolve", {"chrom": "1", "pos": 169549811})

        self.assertEqual(resolved["sample_context"]["matches"][0]["observed_alleles"], ["C", "T"])
        envelope = resolved["evidence_envelope"]
        self.assertIn(
            {
                "action": "read_curated_marker_effect",
                "operation": "health_markers.scan_markers",
                "params": {
                    "domain_ids": ["venous_thrombosis"],
                    "agi_id": resolved["sample_context"]["matches"][0]["agi_id"],
                    "min_depth": 10,
                    "min_genotype_quality": 20,
                },
            },
            envelope["next_actions"],
        )
        self.assertEqual(envelope["finding_state"], "evidence_present")
        self.assertEqual(envelope["coverage"]["libraries"][0]["library"], "clinvar-grch38")
        self.assertEqual(envelope["coverage"]["libraries"][0]["state"], "missing")
        self.assertIn(install_clinvar, envelope["next_actions"])
        self.assertIn(evidence_envelope.LIBRARY_NOT_INSTALLED_GUIDANCE, envelope["guidance"])

        for operation, params in (
            ("variant.gather_gene_context", {"gene": "F5"}),
            ("variant.gather_allele_context", {"chrom": "1", "pos": 169549811, "ref": "C", "alt": "T"}),
        ):
            with self.subTest(operation=operation):
                gathered = call_operation(operation, params)["evidence_envelope"]
                self.assertEqual(gathered["finding_state"], "blocked_missing_library")
                self.assertEqual(gathered["answer_readiness"], "needs_user_install")
                self.assertEqual(gathered["guidance"], ["blocked_missing_library:ask_user_to_install"])
                self.assertEqual(gathered["next_actions"][0]["library"], "clinvar-grch38")

    def test_vcf_build_is_read_from_reference_naming_and_chromosome_length(self) -> None:
        columns = VCF_HEADER.splitlines(keepends=True)[-1]
        headers = {
            "##reference=file:///refs/human_g1k_v37.fasta\n": "GRCh37",
            "##reference=hs37d5.fa\n": "GRCh37",
            "##reference=Homo_sapiens_assembly38.fasta\n": "GRCh38",
            "##contig=<ID=chr1,length=249250621>\n": "GRCh37",
            "##contig=<ID=1,assembly=unnamed,length=248956422>\n": "GRCh38",
        }
        for index, (header_line, build) in enumerate(headers.items()):
            with self.subTest(header_line=header_line):
                source = Path(f"build_{index}.vcf")
                source.write_text("##fileformat=VCFv4.2\n" + header_line + columns, encoding="utf-8")
                self.assertEqual(infer_genome_build_from_vcf(source), build)

    def test_parse_reports_an_assumed_build_when_the_vcf_names_none(self) -> None:
        columns = VCF_HEADER.splitlines(keepends=True)[-1]
        source = Path("unnamed.vcf")
        source.write_text("##fileformat=VCFv4.2\n" + columns + _variant_row("2", 1000, "A", "G", "0/1"), encoding="utf-8")

        parsed = call_operation("genomi.parse_source", {"source": str(source)})

        self.assertEqual(
            parsed["warnings"],
            [{"code": "genome_build_assumed:confirm_build_or_reparse_with_genome_build", "assumed_genome_build": "GRCh38"}],
        )
        named = Path("named.vcf")
        named.write_text(
            "##fileformat=VCFv4.2\n##reference=hs37d5.fa\n" + columns + _variant_row("2", 1000, "A", "G", "0/1"),
            encoding="utf-8",
        )
        self.assertEqual(call_operation("genomi.parse_source", {"source": str(named)})["genome_build"], "GRCh37")

    def test_index_without_a_supported_build_asks_for_a_reparse(self) -> None:
        with self.assertRaises(OperationError) as raised:
            _agi_marker_build(None)

        self.assertEqual(raised.exception.code, "missing_context")
        self.assertEqual(raised.exception.details["supported_genome_builds"], ["GRCh37", "GRCh38"])
        self.assertEqual(raised.exception.details["next_actions"][0]["operation"], "genomi.parse_source")
        self.assertEqual(_agi_marker_build("hg19"), "GRCh37")
