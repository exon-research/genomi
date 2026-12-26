"""Compare historical calls only to the extent that each snapshot measured them."""

from __future__ import annotations

import unittest

from genomi.capabilities.evidence_updates import snapshot_store
from genomi.capabilities.evidence_updates.clinvar_changes import compare_classifications
from genomi.operations import call_operation
from tests import test_evidence_updates as fx


def finding(gt, alts=None, **fields):
    result = dict(chrom="1", pos=1000, ref="A", alt="G", genotype=gt, clinical_significance="Benign")
    if alts:
        result["genotype_alts"] = alts
    return {**result, **fields}


def compare(old, new):
    return compare_classifications({"1": old}, {"1": new}, limit=10)


def coverage(*, compared=0, partial_with_target_dosage=0, copy_pattern_only=0, untracked=0):
    return dict(compared=compared, partial_with_target_dosage=partial_with_target_dosage,
                copy_pattern_only=copy_pattern_only, untracked=untracked)


class GenotypeHistoryTests(unittest.TestCase):
    def test_copy_and_phase_evidence_survives_index_and_representation_changes(self):
        for old, new in (
            (finding("0/2"), finding("1/0", ["G", "C"])),
            (finding("2|0"), finding("1|0", ["G", "C"])),
            (finding("2"), finding("1")),
            (finding("1|2", ["C", "G"]), finding("2|1", ["G", "C"])),
            (finding("0/1", observed_genotypes=["G/A", "A/G"]), finding("0/1")),
            (finding("1|0", observed_genotypes=["g|a"]), finding("1|0")),
            (finding("GA", match_basis="consumer_array_allele_inference"), finding("0/1")),
            (finding("C/G"), finding("1/2", ["G", "C"])),
        ):
            with self.subTest(old=old, new=new):
                result = compare(old, new)
                self.assertEqual(result["change_counts"]["unchanged"], 1)
                self.assertEqual(result["genotype_coverage"], coverage(compared=1))

    def test_a_missing_vector_cannot_determine_which_alt_was_on_each_copy(self):
        for gt, alts in (("1|2", ["C", "G"]), ("2|1", ["G", "C"]), ("1|2", ["G", "C"])):
            with self.subTest(gt=gt, alts=alts):
                result = compare(finding("1|2"), finding(gt, alts))
                self.assertEqual(result["genotype_coverage"], coverage(partial_with_target_dosage=1))
                self.assertEqual(result["change_counts"]["unchanged"], 1)

    def test_measured_copy_phase_and_dosage_changes_remain_visible(self):
        for old, new in (
            (finding("0|2"), finding("2|0", ["C", "G"])),
            (finding("2"), finding("2/2", ["C", "G"])),
            (finding("1/2", ["C", "G"]), finding("1/2", ["T", "G"])),
            (finding("1|2", ["C", "G"]), finding("1|2", ["G", "C"])),
            (finding("1/2"), finding("2/2", ["C", "G"])),
            (finding("1/2"), finding("0/2", ["C", "G"])),
            (finding("1/2"), finding("2", ["C", "G"])),
            (finding("1/2"), finding("2|1", ["G", "C"])),
        ):
            with self.subTest(old=old, new=new):
                change, = compare(old, new)["context_changed"]
                self.assertEqual((change["from"]["genotype"], change["to"]["genotype"]),
                                 (old["genotype"], new["genotype"]))
                self.assertEqual(change["to"]["genotype_alts"], new["genotype_alts"])

    def test_target_dosage_can_change_without_resolving_the_other_allele(self):
        old = finding("1/2")
        new = finding("2/2", ["C", "G"], clinical_significance="Pathogenic")
        result = compare(old, new)
        change, = result["reclassified"]
        self.assertEqual(result["change_counts"]["context_changed"], 0)
        self.assertEqual(change["genotype_comparison"], "partial_with_target_dosage")
        self.assertEqual((change["from"]["alt_allele_count"], change["to"]["alt_allele_count"]), (1, 2))
        self.assertEqual(result["pathogenic_classification_change_count"], 1)

    def test_unequal_multiplicities_do_not_identify_the_target_count(self):
        old = finding("1/2/2")
        renumbered = compare(old, finding("2/1/1", ["G", "C"]))
        self.assertEqual(renumbered["genotype_coverage"], coverage(copy_pattern_only=1))
        self.assertEqual(renumbered["change_counts"]["unchanged"], 1)
        changed = compare(old, finding("2/2/2", ["C", "G"]))
        self.assertEqual(changed["context_changed"][0]["genotype_comparison"], "copy_pattern_only")

    def test_incomplete_measurements_cannot_imply_a_genotype_change(self):
        current = finding("2/2", ["C", "G"], genes=["NEW"])
        for prior in (
            finding("./2"), finding(None, sample_call_state="discordant"),
            finding("1/2", observed_genotypes=["1/2"]),
        ):
            with self.subTest(prior=prior):
                result = compare(prior, current)
                self.assertEqual(result["genotype_coverage"], coverage(untracked=1))
                self.assertEqual(result["compared_fields"], ["clinical_significance", "review_status", "conditions", "genes"])
                change, = result["context_changed"]
                self.assertEqual(change["genotype_comparison"], "untracked")
                self.assertEqual(change["to"], {"clinical_significance": "Benign", "review_status": None, "genes": ["NEW"]})

    def test_lost_and_new_records_are_outside_genotype_comparison(self):
        result = compare_classifications({"1": finding("1/2")}, {"2": finding("1/2", ["C", "G"])}, limit=1)
        self.assertEqual(result["genotype_coverage"], coverage())
        self.assertEqual(result["no_longer_matched"][0]["genotype"], "1/2")
        self.assertEqual(result["newly_matched"][0]["genotype_alts"], ["C", "G"])

    def test_genotype_coverage_partitions_all_paired_records_across_pages(self):
        earlier = {"1": finding("0/1"), "2": finding("1/2"), "3": finding("1/2/2"), "4": finding(None)}
        current = {key: finding("1/2", ["C", "G"], clinical_significance="Pathogenic") for key in earlier}
        for offset in (0, 2):
            result = compare_classifications(earlier, current, limit=2, offset=offset)
            self.assertEqual(len(result["reclassified"]), 2)
            self.assertEqual(result["genotype_coverage"], coverage(
                compared=1, partial_with_target_dosage=1, copy_pattern_only=1, untracked=1,
            ))

    def test_single_call_can_already_be_present_among_concordant_observations(self):
        current = finding("1/2", ["C", "G"], observed_genotypes=["A/G", "C/G"], sample_call_state="concordant")
        result = compare(finding("0/1"), current)
        self.assertEqual(result["change_counts"]["unchanged"], 1)
        self.assertEqual(result["genotype_coverage"], coverage(partial_with_target_dosage=1))


class HistoricalSnapshotTests(fx.EvidenceUpdateTestCase):
    def setUp(self):
        super().setUp()
        self.release = (
            "##fileformat=VCFv4.2\n##fileDate=2026-01-05\n##reference=GRCh38\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
            "1\t1000\t1001\tA\tC\t.\t.\tALLELEID=101;CLNSIG=Benign;CLNREVSTAT=criteria_provided,_single_submitter\n"
            "1\t1000\t1002\tA\tG\t.\t.\tALLELEID=102;CLNSIG=Benign;CLNREVSTAT=criteria_provided,_single_submitter\n"
        )
        self.install_clinvar_release(self.release, retrieved_at=fx.EARLIER_RETRIEVED_AT)
        self.path = self.genomi_home / "calls.vcf"
        header = "".join(line for line in fx.GENOME.read_text().splitlines(True) if line.startswith("#"))
        self.path.write_text(header + "1\t1000\t.\tA\tC,G\t99\tPASS\t.\tGT:DP:GQ\t1/2:40:99\n")
        self.store = snapshot_store.store_path(self.parse(self.path)["work_dir"])
        call_operation(fx.RECORD, {})
        latest, = snapshot_store.list_snapshots(self.store, "clinvar")
        self.baseline = snapshot_store.snapshot_findings(self.store, latest["finding_snapshot_id"])
        self.assertEqual(set(self.baseline), {"1001", "1002"})
        for record in self.baseline.values():
            self.assertEqual(record.pop("genotype_alts"), ["C", "G"])
        historical = snapshot_store.record_snapshot(
            self.store, source="clinvar", library=latest["library"], library_version=latest["library_version"],
            library_retrieved_at=latest["library_retrieved_at"], agi_snapshot_id=latest["agi_snapshot_id"],
            findings=self.baseline,
        )
        self.snapshot_id = historical["finding_snapshot_id"]

    def test_same_release_and_reparse_retain_both_carried_records(self):
        self.assertEqual(call_operation(fx.COMPARE, {})["comparison_state"], "library_unchanged_since_snapshot")
        self.assertEqual(call_operation(fx.RECORD, {})["finding_snapshot"]["finding_snapshot_id"], self.snapshot_id)
        call_operation("genomi.parse_source", {"source": str(self.path), "force": True})
        result = call_operation(fx.COMPARE, {"finding_snapshot_id": self.snapshot_id})
        self.assertTrue(result["active_genome_index_changed_since_snapshot"])
        self.assertEqual(result["comparison_state"], "no_changes_found")
        self.assertEqual(result["change_counts"]["unchanged"], 2)
        self.assertEqual(result["genotype_coverage"], coverage(partial_with_target_dosage=2))
        self.assertEqual(result["compared_fields"], ["clinical_significance", "review_status", "conditions", "genes",
                                                     "genotype_copy_pattern", "alt_allele_count"])
        self.assertIn("genotype_comparison_incomplete:do_not_infer_changes_or_stability_of_unresolved_alleles",
                      result["evidence_envelope"]["guidance"])
        self.assertEqual(snapshot_store.snapshot_findings(self.store, self.snapshot_id), self.baseline)

    def test_reclassification_keeps_current_support_separate_from_the_incomplete_baseline(self):
        release = self.release.replace("2026-01-05", "2026-02-02").replace("CLNSIG=Benign", "CLNSIG=Pathogenic", 1)
        self.install_clinvar_release(release, retrieved_at=fx.LATER_RETRIEVED_AT)
        result = call_operation(fx.COMPARE, {})
        self.assertEqual(result["change_counts"]["unchanged"], 1)
        self.assertEqual(result["change_counts"]["context_changed"], 0)
        row, = result["reclassified"]
        self.assertEqual(row["from"], {"clinical_significance": "Benign", "review_status": fx.SINGLE_SUBMITTER})
        self.assertEqual(row["to"], {"clinical_significance": "Pathogenic", "review_status": fx.SINGLE_SUBMITTER})
        self.assertEqual(row["genotype_comparison"], "partial_with_target_dosage")
        self.assertEqual((row["genotype"], row["genotype_alts"]), ("1/2", ["C", "G"]))
        self.assertEqual((row["support_status"], row["alt_allele_count"]), ("supported", 1))
