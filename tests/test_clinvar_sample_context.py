"""Release identity and sample genotype have different sources of uncertainty."""

from genomi.operations import call_operation
from tests import test_evidence_updates as fx


class SampleContextTests(fx.EvidenceUpdateTestCase):
    def read(self, second_line, *, reverse=False):
        self.install_earlier_release()
        path = self.genomi_home / f"calls-{reverse}.vcf"
        lines = fx.GENOME.read_text().splitlines()
        index = next(i for i, s in enumerate(lines) if s.startswith("1\t1000\t"))
        lines.insert(index + int(reverse), second_line.replace(" ", "\t"))
        path.write_text("\n".join(lines) + "\n")
        run = self.parse(path)
        inventory = call_operation("clinvar.scan_candidates", {})
        row, = [
            row for group in inventory["candidates_by_evidence_group"] for row in group["candidates"]
            if row["variant"].removeprefix("chr") == "1-1000-A-G"
        ]
        recorded = call_operation(fx.RECORD, {})
        self.assertEqual(recorded["status"], "completed")
        sid = recorded["finding_snapshot"]["finding_snapshot_id"]
        snapshots = fx.snapshot_store.snapshot_findings(fx.snapshot_store.store_path(run["work_dir"]), sid)
        self.install_later_release()
        compared = call_operation(fx.COMPARE, {})
        self.assertEqual(compared["comparison_state"], "changes_found")
        changed = {r["pos"]: r for r in compared["reclassified"]}
        self.assertEqual(changed[2000]["genotype"], "0/1")
        self.assertEqual(changed[2000]["support_status"], "supported")
        return row, snapshots["9001000"], changed[1000], recorded

    def test_equivalent_genotype_spelling_and_additional_alias_do_not_block_history(self):
        for reverse in (False, True):
            row, saved, change, _ = self.read("1 1000 rs88 A G 99 PASS . GT:DP:GQ 1/0:24:70", reverse=reverse)
            self.assertEqual(row["sample_call_state"], "concordant")
            self.assertEqual((row["genotype"], saved["genotype"], change["genotype"]), ("0/1",) * 3)
            self.assertEqual(change["alt_allele_count"], 1)

    def test_matching_allele_across_alt_vectors_keeps_its_genotype_key(self):
        row, saved, change, _ = self.read("1 1000 . A C,G 99 PASS . GT:DP:GQ 2/0:72:99")
        self.assertEqual(saved["genotype"], "2/0")
        self.assertEqual((saved["genotype_alts"], change["genotype_alts"]), (["C", "G"], ["C", "G"]))
        self.assertEqual((row["sample_call_state"], change["alt_allele_count"]), ("concordant", 1))

    def test_explicit_zero_in_an_unmatched_call_contradicts_an_alternate(self):
        for reverse in (False, True):
            row, saved, change, recorded = self.read("1 1000 . A G 99 PASS . GT:DP:GQ 0/0:39:90", reverse=reverse)
            for entry in (row, saved, change):
                self.assertEqual(entry["sample_call_state"], "discordant")
                self.assertIsNone(entry.get("genotype"))
                self.assertEqual(entry["locus_issues"], ["conflicting_genotypes"])
            self.assertEqual(recorded["unresolved_sample_calls"], 1)
            self.assertEqual(row["genotype_support"], "unknown")
            self.assertEqual(change["support_status"], "unknown")
            self.assertIsNone(change.get("alt_allele_count"))

    def test_discordant_positive_rows_do_not_erase_the_clinvar_record(self):
        row, saved, change, _ = self.read("1 1000 . A G 99 PASS . GT:DP:GQ 1/1:45:97")
        self.assertEqual({call["genotype"] for call in row["sample_calls"]}, {"1/1", "0/1"})
        self.assertEqual(saved["sample_call_state"], "discordant")
        self.assertEqual(change["support_status"], "unknown")
        self.assertEqual(change["to"]["clinical_significance"], "Likely_pathogenic")

    def test_site_evidence_with_no_sample_depth_retains_only_measured_dosage(self):
        self.install_earlier_release()
        path = self.genomi_home / "no-depth.vcf"
        path.write_text(fx.GENOME.read_text().replace(".\tGT:DP:GQ\t0/1:40:99", "DP=980\tGT:GQ\t0/1:99"))
        self.parse(path)
        call_operation(fx.RECORD, {})
        self.install_later_release()
        changed = call_operation(fx.COMPARE, {})["reclassified"]
        for row in changed:
            self.assertEqual((row["alt_allele_count"], row["support_status"]), (1, "unknown"))
            self.assertIsNone(row.get("depth"))
        self.assertEqual(len(changed), 2)
