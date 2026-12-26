"""Screen inventory, review limits and copy observations must agree in the public operation."""

from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation

from tests.test_rare_variant_assessment import SCREEN, TRIAGE, _gene, _vcf
from tests.test_rare_variant_records import CONFLICT, EXPERT, _record
from tests.test_rare_variants import SINGLE, RareVariantTestCase, _clinvar_row


def _genes(row, symbols):
    left, fields = row.split(";GENEINFO=", 1)
    return left + ";GENEINFO=" + symbols + ";" + fields.split(";", 1)[1]


class SecondaryScopeTests(RareVariantTestCase):
    def test_unlinked_record_survives_without_upgrading_the_qualifying_call(self):
        self._parse("calls.vcf", _vcf(
            "1 110 . A G . PASS . GT:DP:GQ 0/1:33:90",
            "1 210 . A G . PASS . GT:DP:GQ 0/1:36:85",
        ))
        for genes in ("MUTYH:4595|SECOND:123", "SECOND:123|MUTYH:4595", "MUTYH:111|MUTYH:222"):
            self._install_clinvar([
                _record(110, 16, "MUTYH", "missense_variant"),
                _genes(_record(210, 17, "MUTYH", "nonsense"), genes),
            ])
            screen = call_operation(SCREEN, {})
            gene = _gene(screen, "MUTYH")
            self.assertEqual(gene["listed_clinvar_variant_count"], 1)
            self.assertEqual(gene["withheld_reasons"], {"unresolved_multiple_clinvar_genes": 1})
            self.assertEqual(gene["withheld_clinvar_variant_count"], 1)
            only, = screen["findings"]
            self.assertEqual(only["screen_copy_fit"], "single_copy_below_requirement")
            record, = screen["unassigned_matches"]
            self.assertEqual(record["clinvar"]["clinvar_id"], "17")
            self.assertEqual(record["record_consequence"]["terms"], ["nonsense"])
            self.assertEqual(record["genotype"]["zygosity"], "heterozygous")
            self.assertEqual(len(record["reported_genes"]), 2)
            self.assertEqual(screen["evidence_envelope"]["coverage"]["withheld_gene_allele_count"], 1)
            self.assertEqual(present_result(SCREEN, screen)["unassigned_matches"][0]["screen_gene"], "MUTYH")

    def test_single_record_must_support_its_own_truncation_and_gene(self):
        self._parse("calls.vcf", _vcf(
            "1 110 . A G . PASS . GT:DP:GQ 0/1:33:90",
            "1 220 . A G . PASS . GT:DP:GQ 0/1:37:90",
        ))
        records = [
            _genes(_record(110, 42, "TTN", "nonsense"), "TTN:7273|OTHER:90"),
            _record(110, 43, "TTN", "missense_variant"),
            _record(220, 44, "TTN", "splice_donor_variant"),
            _genes(_record(330, 45, "TTN", "frameshift_variant"), "TTN:isoform:99"),
            _record(440, 46, "BRCA1", "nonsense", alt="<DEL>"),
            _record(550, 47, "BRCA1", "nonsense", extra=";SVTYPE=DEL"),
        ]
        self._install_clinvar(records)
        screen = call_operation(SCREEN, {})
        self.assertEqual(screen["findings"], [])
        gene = _gene(screen, "TTN")
        self.assertEqual(gene["screen_state"], "screen_eligibility_unresolved")
        self.assertEqual(gene["withheld_reasons"], {
            "unresolved_multiple_clinvar_genes": 1, "truncation_not_established": 1,
        })
        self.assertEqual(_gene(screen, "BRCA1")["listed_clinvar_variant_count"], 0)
        self.assertEqual(screen["evidence_envelope"]["finding_state"], "not_assessed")
        # A separate assertion can qualify the same change on its own evidence.
        self._install_clinvar([*records, _record(110, 48, "TTN", "frameshift_variant")])
        updated = call_operation(SCREEN, {})
        only, = updated["findings"]
        self.assertEqual(only["clinvar"]["clinvar_id"], "48")
        self.assertEqual(only["screen_copy_fit"], "copy_requirement_met")
        self.assertEqual(_gene(updated, "TTN")["withheld_clinvar_variant_count"], 1)

    def test_competing_assertions_keep_their_source_scope_on_the_same_allele(self):
        self._parse("calls.vcf", _vcf("1 280 . A G . PASS . GT:DP:GQ 0/1:39:84"))
        for flag in ("SVTYPE=INS", "CN=3"):
            records = [
                _record(280, 19, "BRCA2", "frameshift_variant"),
                _record(280, 20, "BRCA2", "missense_variant", review=EXPERT, extra=";" + flag),
            ]
            for ordered in (records, list(reversed(records))):
                self._install_clinvar(ordered)
                for _ in range(2):  # new and cached matches
                    result = call_operation(SCREEN, {})
                    only, = result["findings"]
                    self.assertEqual(only["clinvar"]["clinvar_id"], "19")
                    self.assertEqual(only["consequence"]["terms"], ["frameshift_variant"])

    def test_review_keeps_each_unresolved_assertion_when_another_supports_the_same_allele(self):
        self._parse("calls.vcf", _vcf("1 260 . A G . PASS . GT:DP:GQ 0/1:39:84"))
        leads = [
            _record(260, 11, "TTN", "splice_acceptor_variant"),
            _genes(_record(260, 12, "TTN", "nonsense"), "TTN:7273|SECOND:89"),
        ]
        for records in (leads, [*leads, _genes(_record(260, 13, "TTN", "nonsense"), "TTN:7273")]):
            self._install_clinvar(records)
            result = call_operation(SCREEN, {})
            assigned = len(records) - len(leads)
            self.assertEqual(len(result["findings"]), assigned)
            self.assertEqual(_gene(result, "TTN").get("withheld_clinvar_variant_count", 0), 1 - assigned)
            self.assertCountEqual(
                [(r["clinvar"]["clinvar_id"], r["reason"]) for r in result["unassigned_matches"]],
                [("11", "truncation_not_established"), ("12", "unresolved_multiple_clinvar_genes")],
            )

    def test_pair_requires_the_same_reported_identity_as_well_as_the_same_gene_label(self):
        self._parse("calls.vcf", _vcf(*(
            f"1 {pos} . A G . PASS . GT:DP:GQ 0/1:39:84" for pos in (270, 280, 290)
        )))
        self._install_clinvar([
            _genes(_record(pos, pos, "MUTYH", "missense_variant"), "MUTYH:" + identifier)
            for pos, identifier in ((270, "4595"), (280, "04595"), (290, "98880"))
        ])
        result = call_operation(SCREEN, {})
        self.assertEqual([r["screen_copy_fit"] for r in result["findings"]], [
            "two_variants_in_gene_phase_unknown", "two_variants_in_gene_phase_unknown",
            "single_copy_below_requirement",
        ])
        self.assertEqual(result["findings"][2]["clinvar"]["reported_genes"][0]["ncbi_gene_id"], "98880")

    def test_opposing_primary_labels_are_separate_from_a_qualified_pathogenic_assertion(self):
        self._parse("calls.vcf", _vcf("1 260 . A G . PASS . GT:DP:GQ 0/1:39:84"))
        for term in ("Benign", "Uncertain_significance", CONFLICT):
            self._install_clinvar([_record(260, 21, "BRCA2", "nonsense", label=f"Likely_pathogenic|{term}")])
            result = call_operation(SCREEN, {})
            self.assertEqual(result["findings"], [])
            pending, = result["unassigned_matches"]
            self.assertEqual(pending["reason"], "conflicting_classification")
            self.assertEqual(pending["clinvar"]["clinical_significance"], f"Likely_pathogenic|{term}")

    def test_exact_allele_requires_qualifying_evidence_in_this_release(self):
        self._parse("calls.vcf", _vcf("6 26092913 . G A . PASS . GT:DP:GQ 1/1:26:99"))
        for label in (CONFLICT + "|other|risk_factor", "Benign", "Uncertain_significance", "Likely_pathogenic"):
            self._install_clinvar([
                _clinvar_row("6", 26092913, 71, "G", "T", "Pathogenic", SINGLE, "HFE", "SO:0|missense_variant", ";RS=1800562"),
                _clinvar_row("6", 26092913, 72, "G", "A", label, SINGLE, "HFE", "SO:0|missense_variant"),
            ])
            result = call_operation(SCREEN, {})
            count = int(label == "Likely_pathogenic")
            self.assertEqual(_gene(result, "HFE")["listed_clinvar_variant_count"], count)
            self.assertEqual(len(result["findings"]), count)
            if label.startswith(CONFLICT):
                row, = result["unassigned_matches"]
                self.assertEqual(row["reason"], "conflicting_classification")
                self.assertEqual(row["clinvar"]["clinical_significance"], label)
            if count:
                self.assertEqual(result["findings"][0]["variant"]["alt"], "A")

    def test_inheritance_describes_the_gene_even_when_significance_is_unknown(self):
        self._install_gene_libraries()
        self._parse("calls.vcf", _vcf("1 120 . A G . PASS . GT:DP:GQ 0/1:30:81"))
        self._install_clinvar([_record(120, 1, "CFTR", "missense_variant", label="Uncertain_significance")])
        row, = call_operation(TRIAGE, {})["candidates"]
        self.assertEqual(row["clinvar"]["classification"], "uncertain_significance")
        self.assertEqual(row["inheritance_fit"]["state"], "single_copy_in_recessive_gene")
