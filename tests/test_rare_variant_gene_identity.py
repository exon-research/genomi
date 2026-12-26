"""Exercise record-scoped ClinVar and HPO identities through the public operations."""

from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation
from genomi.runtime.paths import genomi_data_root
from tests.test_rare_variant_assessment import SCREEN, TRIAGE, _vcf
from tests.test_rare_variant_gene_assignment import _annotation
from tests.test_rare_variants import RareVariantTestCase


class RareVariantGeneIdentityTests(RareVariantTestCase):
    def _calls(self, *positions):
        self._parse("sample.vcf", _vcf(*(
            f"1 {pos} . A G . PASS . GT:DP:GQ 0/1:36:85" for pos in positions
        )))

    def _hpo(self, header, *rows):
        self._install_gene_libraries()
        path = genomi_data_root() / "resources" / "hpo" / "phenotype_to_genes.txt"
        path.write_text("\n".join((header, *rows)) + "\n", encoding="utf-8")

    def test_reported_labels_are_record_local_and_gene_ids_pair_across_labels(self):
        self._calls(100, 200, 300, 400)
        self._install_gene_libraries()
        results = []
        for labels in ("old:Name:1080|Alias:1080", "Alias:1080|old:Name:1080"):
            records = [
                _annotation(100, labels),
                _annotation(100, "Other:672", label="Uncertain_significance"),
                _annotation(200, "Cftr:1080"),
                _annotation(300, "old:Name:1080|BRCA1:672"),
                _annotation(400, "old:Name:1080", frequency=0.03),
            ]
            self._install_clinvar(records if not results else records[::-1])
            result = call_operation("genomi.invoke", {"tool": TRIAGE, "params": {"hpo_ids": ["HP:0002110"]}})
            results.append(result["candidates"])
            rows = {row["variant"]["pos"]: row for row in result["candidates"]}
            self.assertEqual(rows[100]["inheritance_fit"]["other_rows_in_gene"], ["1-200-A-G"])
            self.assertEqual(rows[200]["inheritance_fit"]["other_rows_in_gene"], ["1-100-A-G"])
            self.assertEqual(rows[100]["clinvar"]["reported_genes"], [
                {"symbol": "Alias", "ncbi_gene_id": "1080"},
                {"symbol": "old:Name", "ncbi_gene_id": "1080"},
            ])
            self.assertEqual(rows[200]["gene"], "Cftr")
            self.assertEqual(rows[200]["gene_constraint"]["transcript"], "ENST2")
            self.assertEqual(rows[200]["inheritance_fit"]["gene_inheritance_modes"], ["autosomal_recessive"])
            self.assertIsNone(rows[100].get("gene_constraint"))
            self.assertIsNone(rows[100]["inheritance_fit"].get("gene_inheritance_modes"))
            self.assertEqual(rows[100]["phenotype_match"]["matched_hpo_ids"], ["HP:0002110"])
            self.assertEqual(rows[300]["gene_assignment"], "unresolved_multiple_clinvar_genes")
            self.assertEqual(rows[300]["overlapping_genes"]["old:Name"]["phenotype_match"]["matched_count"], 1)
            self.assertEqual(rows[300]["genotype"]["depth"], 36)
            common, = result["pathogenic_assertions_above_frequency_threshold"]
            self.assertEqual(common["gene"], "old:Name")
            self.assertEqual(common["clinvar"]["reported_genes"], [{"symbol": "old:Name", "ncbi_gene_id": "1080"}])
            self.assertEqual(result["evidence_envelope"]["observations"]["genes_with_more_than_one_candidate"], 1)
        self.assertEqual(results[0], results[1])

    def test_same_label_with_distinct_ids_never_conflates_annotations_or_partners(self):
        self._calls(100, 200, 300)
        self._install_gene_libraries()
        self._install_clinvar([
            _annotation(100, "CFTR:1080"), _annotation(200, "cftr:672"), _annotation(300, "CFTR:672|CFTR:1080"),
        ])
        result = call_operation(TRIAGE, {"hpo_ids": ["HP:0003002", "HP:0002110"]})
        rows = {row["variant"]["pos"]: row for row in result["candidates"]}
        self.assertEqual(result["evidence_envelope"]["observations"]["genes_with_more_than_one_candidate"], 0)
        for pos, term in ((100, "HP:0002110"), (200, "HP:0003002")):
            self.assertEqual(rows[pos]["inheritance_fit"], {"state": "single_copy_gene_inheritance_not_available"})
            self.assertIsNone(rows[pos].get("gene_constraint"))
            self.assertEqual(rows[pos]["phenotype_match"]["matched_hpo_ids"], [term])
        self.assertEqual(rows[300]["gene_assignment"], "unresolved_multiple_clinvar_genes")
        self.assertEqual(rows[300]["inheritance_fit"], {"state": "gene_assignment_unresolved"})
        by_id = rows[300]["overlapping_genes"]["CFTR"]["by_ncbi_gene_id"]
        self.assertEqual(by_id["1080"]["phenotype_match"]["matched_hpo_ids"], ["HP:0002110"])
        self.assertEqual(by_id["672"]["phenotype_match"]["matched_hpo_ids"], ["HP:0003002"])

    def test_hpo_respects_declared_ids_case_and_missing_data_in_both_directions(self):
        self._calls(100, 200, 300, 400, 500)
        self._install_clinvar([
            _annotation(100, "Shared:1001"), _annotation(200, "Unknown:222"),
            _annotation(300, "OnlySymbol"), _annotation(400, "Unlisted:44"), _annotation(500, "Mismatch:72"),
        ])
        hpo_ids = ["HP:0001250", "HP:0002110", "HP:0003002"]
        annotations = [
            "HP:0002110\tFirst\t1001\tNewName", "HP:0002110\tFirst\t1001\tNewName",
            "HP:0003002\tSecond\t2002\tshared", "HP:0001250\tThird\t.\tUNKNOWN",
            "HP:0002110\tFirst\t333\tOnlySymbol", "HP:0003002\tSecond\t73\tMismatch",
        ]
        candidates = []
        for header in ("hpo_id\thpo_name\tncbi_gene_id\tgene_symbol",
                       "#HPO-ID\tHPO-Name\tentrez-gene-id\tentrez-gene-symbol",
                       "#Format: HPO-ID<tab>HPO-Name<tab>entrez-gene-id<tab>entrez-gene-symbol"):
            self._hpo(header, *(annotations if not candidates else annotations[::-1]))
            result = call_operation(TRIAGE, {"hpo_ids": hpo_ids})
            candidates.append(result["candidates"])
            rows = {row["variant"]["pos"]: row for row in result["candidates"]}
            shared = rows[100]["phenotype_match"]
            self.assertEqual(shared["matched_hpo_ids"], ["HP:0002110"])
            self.assertEqual(shared["matches"], [
                {"symbol": "NewName", "ncbi_gene_id": "1001", "matched_by": "ncbi_gene_id", "hpo_ids": ["HP:0002110"]}
            ])
            self.assertEqual(shared["conflicting_annotations"], [
                {"symbol": "shared", "ncbi_gene_id": "2002", "hpo_ids": ["HP:0003002"]}
            ])
            self.assertEqual(rows[200]["phenotype_match"]["matches"], [
                {"symbol": "UNKNOWN", "matched_by": "symbol", "hpo_ids": ["HP:0001250"]}
            ])
            self.assertEqual(rows[300]["phenotype_match"]["matches"][0]["matched_by"], "symbol")
            self.assertEqual(rows[300]["clinvar"]["reported_genes"], [{"symbol": "OnlySymbol"}])
            self.assertEqual(rows[200]["inheritance_fit"]["state"], "single_copy_gene_inheritance_not_available")
            self.assertIsNone(rows[400].get("phenotype_match"))
            conflict = rows[500]["phenotype_match"]
            self.assertEqual(conflict["conflicting_annotations"][0]["ncbi_gene_id"], "73")
            self.assertIsNone(conflict.get("matched_count"))
        for compared in candidates[1:]:
            self.assertEqual(candidates[0], compared)

    def test_symbol_only_identity_is_separate_and_generic_id_columns_do_not_imply_ncbi(self):
        self._calls(100, 200, 300, 400, 500)
        self._hpo("hpo_id\thpo_name\tgene_id\tgene_symbol",
                  "HP:0003002\tOne\t712\tOther", "HP:0002110\tTwo\t2\tLocal")
        self._install_clinvar([
            _annotation(100, "Local:712"), _annotation(200, "Local"), _annotation(300, "local:."),
            _annotation(400, "First:0"), _annotation(500, "Second:-1"),
        ])
        result = call_operation(TRIAGE, {"hpo_ids": ["HP:0003002", "HP:0002110"]})
        rows = {row["variant"]["pos"]: row for row in result["candidates"]}
        self.assertEqual(rows[100]["phenotype_match"]["matched_hpo_ids"], ["HP:0002110"])
        self.assertEqual(rows[100]["phenotype_match"]["matches"][0]["matched_by"], "symbol")
        self.assertEqual(rows[100]["inheritance_fit"]["state"], "single_copy_gene_inheritance_not_available")
        self.assertEqual(rows[200]["inheritance_fit"]["other_rows_in_gene"], ["1-300-A-G"])
        self.assertEqual(rows[300]["clinvar"]["reported_genes"], [{"symbol": "local"}])
        self.assertEqual(rows[400]["clinvar"]["reported_genes"], [{"symbol": "First"}])
        self.assertEqual(rows[500]["clinvar"]["reported_genes"], [{"symbol": "Second"}])
        self.assertEqual(result["evidence_envelope"]["observations"]["genes_with_more_than_one_candidate"], 1)

    def test_presentation_preserves_all_pairs_and_screen_keeps_its_own_scope(self):
        self._calls(100, 200)
        genes = [f"Gene{index:02d}:{index}" for index in range(1, 33)]
        self._install_clinvar([_annotation(100, "|".join(genes)), _annotation(200, "MUTYH:1")])
        triage = present_result(TRIAGE, call_operation(TRIAGE, {}))
        overlap = next(row for row in triage["candidates"] if row["variant"]["pos"] == 100)
        self.assertEqual(overlap["clinvar"]["reported_genes"], [
            {"symbol": f"Gene{index:02d}", "ncbi_gene_id": str(index)} for index in range(1, 33)
        ])
        finding, = call_operation(SCREEN, {})["findings"]
        self.assertEqual(finding["gene"], "MUTYH")
        self.assertEqual(finding["acmg_reporting_fit"], "single_copy_carrier_below_reporting_rule")

    def test_each_records_own_labels_control_symbol_lookup_and_conflict_evidence(self):
        self._calls(100, 200, 300)
        self._install_clinvar([
            _annotation(100, "Aname:008|Zname:008"), _annotation(200, "Bname:8"), _annotation(300, "Other:88"),
        ])
        self._hpo(
            "ncbi_gene_id\tgene_symbol\thpo_id\thpo_name",
            "8\tDifferent\tHP:0001250\tOther term", "10\tZname\tHP:0002110\tRequested",
            ".\tBNAME\tHP:0002110\tRequested", "88\tOther\t.\tNo term",
        )
        operation = "genomi.invoke"
        result = present_result(operation, call_operation(operation, {
            "tool": TRIAGE, "params": {"hpo_ids": ["HP:0002110"]},
        }))
        rows = {row["variant"]["pos"]: row for row in result["candidates"]}
        self.assertEqual(rows[100]["inheritance_fit"]["other_rows_in_gene"], ["1-200-A-G"])
        self.assertEqual(rows[100]["clinvar"]["reported_genes"], [
            {"symbol": "Aname", "ncbi_gene_id": "008"}, {"symbol": "Zname", "ncbi_gene_id": "008"},
        ])
        first = rows[100]["phenotype_match"]
        self.assertEqual((first["matched_count"], first["matched_hpo_ids"]), (0, []))
        self.assertEqual(first["matches"][0]["hpo_ids"], [])
        self.assertEqual(first["conflicting_annotations"], [
            {"symbol": "Zname", "ncbi_gene_id": "10", "hpo_ids": ["HP:0002110"]},
        ])
        second = rows[200]["phenotype_match"]
        self.assertEqual(second["matched_hpo_ids"], ["HP:0002110"])
        self.assertIsNone(second.get("conflicting_annotations"))
        self.assertIsNone(rows[300].get("phenotype_match"))

    def test_missing_ids_cannot_resolve_a_homonym_in_either_source(self):
        self._calls(100, 200, 300, 400)
        self._install_clinvar([
            _annotation(100, "CFTR:1080"), _annotation(200, "cftr:900"),
            _annotation(300, "CFTR:."), _annotation(400, "cftr"),
        ])
        self._hpo("hpo_id\thpo_name\tentrez_gene_id\tgene_symbol", "HP:0002110\tTerm\t0\tCFTR")
        result = call_operation(TRIAGE, {"hpo_ids": ["HP:0002110"]})
        self.assertEqual(result["evidence_envelope"]["observations"]["genes_with_more_than_one_candidate"], 0)
        for row in result["candidates"]:
            self.assertIsNone(row.get("phenotype_match"))
            self.assertIsNone(row.get("gene_constraint"))
            self.assertEqual(row["inheritance_fit"], {"state": "single_copy_gene_inheritance_not_available"})

    def test_presented_term_count_keeps_every_contributing_and_conflicting_label(self):
        self._calls(100)
        self._install_clinvar([_annotation(100, "Target:59")])
        self._hpo(
            "hpo_id\thpo_name\tncbi_gene_id\tgene_symbol",
            *(f"HP:0001250\tTerm\t59\tLabel{i}" for i in range(100, 130)),
            *(f"HP:0002110\tOther\t{i}\tTarget" for i in range(100, 130)),
        )
        result = call_operation(TRIAGE, {"hpo_ids": ["HP:0001250", "HP:0002110"]})
        row, = present_result(TRIAGE, result)["candidates"]
        evidence = row["phenotype_match"]
        self.assertEqual((evidence["matched_hpo_ids"], evidence["matched_count"]), (["HP:0001250"], 1))
        self.assertEqual([entry["symbol"] for entry in evidence["matches"]], [f"Label{i}" for i in range(100, 130)])
        self.assertEqual([entry["ncbi_gene_id"] for entry in evidence["conflicting_annotations"]],
                         [str(i) for i in range(100, 130)])

    def test_named_columns_can_supply_an_id_alone_but_other_namespaces_cannot_supply_a_symbol(self):
        self._calls(100, 200)
        self._install_clinvar([_annotation(100, ".:333"), _annotation(200, "Gene:333")])
        self._hpo("hpo_id\thpo_name\tncbi_gene_id\tdisease_id", "HP:0001250\tTerm\t333\tOther")
        params = {"hpo_ids": ["HP:0001250"]}
        result = call_operation(TRIAGE, params)
        first, second = result["candidates"]
        self.assertEqual(first["clinvar"]["reported_genes"], [{"ncbi_gene_id": "333"}])
        self.assertIsNone(first.get("gene"))
        self.assertEqual(first["inheritance_fit"]["other_rows_in_gene"], [second["row_id"]])
        self.assertEqual(second["phenotype_match"]["matches"], [
            {"ncbi_gene_id": "333", "matched_by": "ncbi_gene_id", "hpo_ids": ["HP:0001250"]},
        ])
        self._hpo("hpo_id\thpo_name\thgnc_id\tdisease_id", "HP:0001250\tTerm\t333\tGene")
        for row in call_operation(TRIAGE, params)["candidates"]:
            self.assertIsNone(row.get("phenotype_match"))
