"""A ClinVar record can name overlapping genes without mapping consequences to them."""

from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation
from tests.test_rare_variant_assessment import TRIAGE, _vcf
from tests.test_rare_variants import SINGLE, RareVariantTestCase


def _annotation(pos: int, genes: str, *, frequency: float = 0.001, label: str = "Pathogenic") -> str:
    return (
        f"1\t{pos}\t{pos}\tA\tG\t.\t.\tALLELEID={pos};CLNSIG={label};CLNREVSTAT={SINGLE};"
        f"GENEINFO={genes};MC=SO:0001587|nonsense,SO:0001583|missense_variant;AF_EXAC={frequency}"
    )


class RareVariantGeneAssignmentTests(RareVariantTestCase):
    def test_overlap_annotations_are_gene_specific_and_do_not_rank_the_allele(self):
        self._install_gene_libraries()
        self._parse("sample.vcf", _vcf(
            "1 100 . A G . PASS . GT:DP:GQ 0/1:30:80",
            "1 200 . A G . PASS . GT:DP:GQ 0/1:30:80",
            "1 300 . A G . PASS . GT:DP:GQ 0/1:30:80",
        ))
        candidates = []
        for genes in ("CFTR:1080|BRCA1:672", "BRCA1:672|CFTR:1080"):
            self._install_clinvar([
                _annotation(100, "GENEX:4"),
                _annotation(200, genes),
                _annotation(200, "MUTYH:3", label="Uncertain_significance"),
                _annotation(300, "GENEY:5"),
            ])
            result = call_operation(TRIAGE, {"hpo_ids": ["HP:0003002"]})
            candidates.append(result["candidates"])
            # Otherwise tied, the earlier position comes first. Neither the
            # HPO hit, the dominant mode nor the lower LOEUF favors the overlap.
            self.assertEqual([r["variant"]["pos"] for r in result["candidates"]], [100, 200, 300])
            row = result["candidates"][1]
            self.assertIsNone(row.get("gene"))
            self.assertIsNone(row.get("phenotype_match"))
            self.assertIsNone(row.get("gene_constraint"))
            self.assertEqual(row["gene_assignment"], "unresolved_multiple_clinvar_genes")
            self.assertEqual(row["inheritance_fit"], {"state": "gene_assignment_unresolved"})
            self.assertEqual(row["genotype"]["alt_allele_count"], 1)
            self.assertEqual(row["consequence"]["terms"], ["nonsense", "missense_variant"])
            self.assertEqual(row["clinvar"]["classification"], "pathogenic_or_likely_pathogenic")
            self.assertEqual(row["rarity"]["max_allele_frequency"], 0.001)
            genes_by_symbol = row["overlapping_genes"]
            self.assertEqual(set(genes_by_symbol), {"BRCA1", "CFTR"})
            brca1, cftr = genes_by_symbol["BRCA1"], genes_by_symbol["CFTR"]
            self.assertEqual(brca1["gene_inheritance_modes"], ["autosomal_dominant"])
            self.assertEqual(cftr["gene_inheritance_modes"], ["autosomal_recessive"])
            self.assertEqual(brca1["inheritance_source"], "GenCC")
            self.assertEqual(brca1["phenotype_match"]["matched_hpo_ids"], ["HP:0003002"])
            self.assertEqual(cftr["phenotype_match"]["matched_count"], 0)
            self.assertEqual(brca1["gene_constraint"]["loeuf"], 0.8312)
            self.assertEqual(cftr["gene_constraint"]["loeuf"], 1.02)
        self.assertEqual(candidates[0], candidates[1])

    def test_only_unique_gene_candidates_can_participate_in_a_pair(self):
        self._install_gene_libraries()
        self._install_clinvar([
            _annotation(100, "CFTR:1080|MUTYH:3"),
            _annotation(200, "CFTR:1080"),
            _annotation(300, "MUTYH:3|mutyh:3"),
            _annotation(400, "MUTYH:3"),
            _annotation(500, "MUTYH:3|CFTR:1080"),
        ])
        self._parse("sample.vcf", _vcf(*(
            f"1 {pos} . A G . PASS . GT:DP:GQ 0/1:30:80" for pos in (100, 200, 300, 400, 500)
        )))
        result = call_operation(TRIAGE, {})
        rows = {r["variant"]["pos"]: r for r in result["candidates"]}
        self.assertEqual(rows[200]["inheritance_fit"]["state"], "single_copy_carrier_of_recessive_gene")
        self.assertEqual(rows[300]["gene"], "MUTYH")
        self.assertEqual(rows[300]["inheritance_fit"]["other_rows_in_gene"], ["1-400-A-G"])
        self.assertEqual(rows[400]["inheritance_fit"]["other_rows_in_gene"], ["1-300-A-G"])
        for pos in (100, 500):
            self.assertEqual(rows[pos]["inheritance_fit"], {"state": "gene_assignment_unresolved"})
        observations = result["evidence_envelope"]["observations"]
        self.assertEqual(observations["genes_with_more_than_one_candidate"], 1)
        self.assertEqual(observations["candidate_count"], 5)
        first, = call_operation(TRIAGE, {"limit": 1})["candidates"]
        self.assertEqual(first, rows[300])

    def test_unresolved_calls_and_common_assertions_keep_their_evidence(self):
        self._install_gene_libraries()
        self._install_clinvar([
            _annotation(100, "MUTYH:3|BRCA1:672"),
            _annotation(200, "CFTR:1080|GENEX:4", frequency=0.02),
        ])
        self._parse("sample.vcf", _vcf(
            "1 100 . A G . PASS . GT:DP:GQ 0/1:5:80",
            "1 200 . A G . PASS . GT:DP:GQ 0/1:30:80",
            "1 200 . A G . PASS . GT:DP:GQ 1/1:30:80",
        ))
        result = call_operation(TRIAGE, {"hpo_ids": ["HP:0002110"]})
        rare, = result["candidates"]
        common, = result["pathogenic_assertions_above_frequency_threshold"]
        self.assertEqual(rare["genotype"]["issue"], "low_depth")
        self.assertEqual(rare["inheritance_fit"]["state"], "zygosity_unresolved")
        self.assertEqual(common["genotype"]["observed_genotypes"], ["A/G", "G/G"])
        self.assertEqual(common["rarity"]["state"], "at_or_above_frequency_threshold")
        self.assertEqual(common["overlapping_genes"]["CFTR"]["phenotype_match"]["matched_count"], 1)
        self.assertEqual(rare["overlapping_genes"]["MUTYH"]["gene_inheritance_modes"], ["autosomal_recessive"])
        for row in (rare, common):
            self.assertIsNone(row.get("gene"))
            self.assertEqual(row["gene_assignment"], "unresolved_multiple_clinvar_genes")
            self.assertEqual(row["genotype"]["zygosity"], "unresolved")
        observations = result["evidence_envelope"]["observations"]
        self.assertEqual(observations["unresolved_candidate_genotypes"], {"low_depth": 1})
        self.assertEqual(observations["pathogenic_assertions_above_frequency_threshold_count"], 1)

    def test_copy_counts_are_independent_of_gene_assignment(self):
        self._install_gene_libraries()
        self._install_clinvar([_annotation(pos, "CFTR:1080|BRCA1:672") for pos in (100, 200, 300, 400)])
        self._parse("sample.vcf", _vcf(
            "1 100 . A G . PASS . GT:DP:GQ 1/1:30:80",
            "1 200 . A G . PASS . GT:DP:GQ 1:30:80",
            "1 300 . A G . PASS . GT:DP:GQ 0/1:30:80",
            "1 400 . A G . PASS . GT:DP:GQ 0/1:30:80",
        ))
        result = call_operation(TRIAGE, {})
        rows = {r["variant"]["pos"]: r for r in result["candidates"]}
        for pos, copies, fit in (
            (100, 2, "two_copies_homozygous"), (200, 1, "non_diploid_call"),
            (300, 1, "gene_assignment_unresolved"), (400, 1, "gene_assignment_unresolved"),
        ):
            self.assertEqual(rows[pos]["gene_assignment"], "unresolved_multiple_clinvar_genes")
            self.assertEqual(rows[pos]["genotype"]["alt_allele_count"], copies)
            self.assertEqual(rows[pos]["inheritance_fit"], {"state": fit})
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["observations"]["genes_with_more_than_one_candidate"], 0)
        self.assertIn("multiple_overlapping_genes:do_not_assign_the_consequence_to_a_specific_gene", envelope["guidance"])

    def test_missing_gene_symbols_do_not_form_a_group_or_imply_a_phenotype_miss(self):
        self._install_gene_libraries()
        self._install_clinvar([_annotation(100, "."), _annotation(200, ".")])
        self._parse("sample.vcf", _vcf(
            "1 100 . A G . PASS . GT:DP:GQ 0/1:30:80",
            "1 200 . A G . PASS . GT:DP:GQ 0/1:30:80",
        ))
        result = call_operation(TRIAGE, {"hpo_ids": ["HP:0003002"]})
        self.assertEqual(len(result["candidates"]), 2)
        for row in result["candidates"]:
            self.assertIsNone(row.get("gene"))
            self.assertIsNone(row.get("phenotype_match"))
            self.assertEqual(row["inheritance_fit"], {"state": "single_copy_gene_inheritance_not_available"})
        self.assertEqual(result["evidence_envelope"]["observations"]["genes_with_more_than_one_candidate"], 0)

    def test_all_overlaps_survive_presentation_without_optional_libraries(self):
        names = [f"GENE{number}" for number in range(30)]
        self._install_clinvar([_annotation(100, "|".join(f"{gene}:{i}" for i, gene in enumerate(names, 1)))])
        self._parse("sample.vcf", _vcf("1 100 . A G . PASS . GT:DP:GQ 0/1:30:80"))
        result = present_result(TRIAGE, call_operation(TRIAGE, {"hpo_ids": ["HP:0003002"]}))
        row, = result["candidates"]
        self.assertEqual(row["overlapping_genes"], {gene: {} for gene in names})
        self.assertEqual(row["inheritance_fit"], {"state": "gene_assignment_unresolved"})
        libraries = {entry["library"]: entry["state"] for entry in result["evidence_envelope"]["coverage"]["libraries"]}
        for library in ("hpo", "gencc", "gnomad-gene-constraint"):
            self.assertEqual(libraries[library], "missing")

    def test_gene_order_cannot_break_a_tie_between_records_with_repeated_ids(self):
        self._parse("sample.vcf", _vcf("1 100 . A G . PASS . GT:DP:GQ 0/1:30:80"))
        candidates = []
        for genes in ("BRCA1:672|ZED:9", "ZED:9|BRCA1:672"):
            self._install_clinvar([_annotation(100, genes), _annotation(100, "MUTYH:3")])
            row, = call_operation(TRIAGE, {})["candidates"]
            candidates.append(row)
        self.assertEqual(candidates[0], candidates[1])
