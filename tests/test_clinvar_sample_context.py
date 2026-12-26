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

    def test_quality_and_identifier_always_come_from_the_displayed_observation(self):
        for reverse in (False, True):
            row, saved, change, _ = self.read("1 1000 rs87 A C,G 98 PASS . GT:DP:GQ 0/2:62:32", reverse=reverse)
            for result in (row, saved, change):
                self.assertEqual((result["rsid"], result["genotype"]), ("rs87", "0/2"))
                self.assertEqual(result["genotype_alts"], ["C", "G"])
            for result in (row, change):
                self.assertEqual((result["depth"], result["genotype_quality"]), (62, 32))
            # The stricter GQ floor selects the other row without changing the source finding.
            stricter = call_operation(fx.COMPARE, {"min_genotype_quality": 55})
            second = next(r for r in stricter["reclassified"] if r["pos"] == 1000)
            self.assertEqual((second["genotype"], second["rsid"]), ("0/1", "rs900001000"))
            self.assertEqual((second["depth"], second["genotype_quality"]), (40, 99))
            self.assertNotIn("genotype", second["from"])
            self.assertNotIn("genotype_alts", second)

    def test_quality_policy_cannot_create_a_release_change(self):
        for second in ("0/2", "2/0", "1/2"):
            self.install_earlier_release()
            path = self.genomi_home / ("policy" + second[0] + ".vcf")
            lines = fx.GENOME.read_text().splitlines()
            extra = f"1 1000 rs99 A C,G 98 PASS . GT:DP:GQ {second}:62:32"
            lines.insert(next(i for i, s in enumerate(lines) if s.startswith("1\t1000\t")), extra.replace(" ", "\t"))
            path.write_text("\n".join(lines) + "\n")
            self.parse(path)
            call_operation(fx.RECORD, {})
            release = fx.EARLIER_RELEASE.read_text().replace("fileDate=2026-01-05", "fileDate=2026-01-19")
            self.install_clinvar_release(release, retrieved_at="2026-01-20T08:00:00+00:00")
            for params in ({}, {"min_genotype_quality": 60}, {"min_depth": 50}):
                result = call_operation(fx.COMPARE, params)
                self.assertEqual(result["change_counts"]["context_changed"], 0)
                self.assertEqual(result["change_counts"]["unchanged"], 6)

    def test_split_multiallelic_call_is_compatible_without_fabricating_an_rsid(self):
        for reverse in (False, True):
            row, saved, change, _ = self.read("1 1000 lab-9 A C,G 99 PASS . GT:DP:GQ 1/2:80:70", reverse=reverse)
            for result in (row, saved, change):
                self.assertEqual(result["sample_call_state"], "concordant")
                self.assertEqual((result["genotype"], result["genotype_alts"]), ("1/2", ["C", "G"]))
                self.assertEqual(result["sample_record_id"], "lab-9")
                self.assertIsNone(result.get("rsid"))
            self.assertIsNone(row["rsid"])
            self.assertEqual(change["alt_allele_count"], 1)
            self.assertEqual(change["support_status"], "supported")

    def test_same_raw_index_can_refer_to_a_different_copy_and_phase_is_retained(self):
        from genomi.capabilities.evidence_updates.clinvar_changes import compare_classifications

        finding = {"chrom": "1", "pos": 1, "ref": "A", "alt": "G", "genotype": "0/1"}
        for gt, alts, different in (
            ("1/0", ["G"], False),
            ("2/0", ["C", "G"], False),
            ("0/1", ["C", "G"], True),
            ("0|1", ["G"], True),
            ("1/1", ["G"], True),
        ):
            other = {**finding, "genotype": gt, "genotype_alts": alts}
            comparison = compare_classifications({"1": finding}, {"1": other}, limit=10)
            self.assertEqual(comparison["change_counts"]["context_changed"], int(different))
