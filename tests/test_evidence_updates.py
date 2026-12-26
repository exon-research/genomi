from __future__ import annotations

import gzip
import json
from pathlib import Path

from genomi.capabilities.evidence_updates import clinvar_changes, snapshot_store
from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context as runtime_context

from tests.support.runtime.genomi import GenomiRuntimeTestCase

DATA = Path(__file__).resolve().parent / "data"
GENOME = DATA / "evidence_updates.genome.vcf"
OTHER_GENOME = DATA / "evidence_updates.other_genome.vcf"
# The two releases classify the seven variants of GENOME differently in known ways:
#   1:1000  Uncertain_significance -> Likely_pathogenic          (reclassified)
#   1:2000  Pathogenic -> Conflicting_classifications            (reclassified)
#   1:3000  Benign, single submitter -> multiple submitters      (review status only)
#   1:4000  absent -> Pathogenic                                 (newly matched)
#   1:5000  Likely_benign -> absent                              (no longer matched)
#   1:6000  drug_response, unchanged
#   1:7000  conflicting, spelled with ClinVar's older term in the earlier release
# 1:8000 changes too, and GENOME does not carry it.
EARLIER_RELEASE = DATA / "evidence_updates.clinvar.2026-01-05.vcf"
LATER_RELEASE = DATA / "evidence_updates.clinvar.2026-02-02.vcf"
EARLIER_RETRIEVED_AT = "2026-01-06T08:00:00+00:00"
LATER_RETRIEVED_AT = "2026-02-03T08:00:00+00:00"

RECORD = "evidence_updates.record_finding_snapshot"
COMPARE = "evidence_updates.compare_finding_snapshot"
SINGLE_SUBMITTER = "criteria_provided,_single_submitter"
MULTIPLE_SUBMITTERS = "criteria_provided,_multiple_submitters,_no_conflicts"


class EvidenceUpdateTestCase(GenomiRuntimeTestCase):
    def install_clinvar_release(self, release_text: str, *, retrieved_at: str) -> None:
        """Put a ClinVar release where the library manager keeps clinvar-grch38, as a refresh does."""

        target = self.genomi_home / "resources" / "clinvar" / "GRCh38" / "clinvar.vcf.gz"
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(target, "wt", encoding="utf-8") as handle:
            handle.write(release_text)
        target.with_name(target.name + ".genomi-manifest.json").write_text(
            json.dumps({"downloaded_at_utc": retrieved_at}), encoding="utf-8"
        )

    def install_earlier_release(self) -> None:
        self.install_clinvar_release(EARLIER_RELEASE.read_text(encoding="utf-8"), retrieved_at=EARLIER_RETRIEVED_AT)

    def install_later_release(self) -> None:
        self.install_clinvar_release(LATER_RELEASE.read_text(encoding="utf-8"), retrieved_at=LATER_RETRIEVED_AT)

    def parse(self, genome: Path) -> dict:
        call_operation("genomi.parse_source", {"source": str(genome)})
        return runtime_context.active_agi_record()


class ClinVarRefreshComparisonTests(EvidenceUpdateTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.install_earlier_release()
        self.parse(GENOME)

    def test_refreshed_library_reports_each_change_between_the_two_versions(self) -> None:
        recorded = call_operation(RECORD, {})
        self.install_later_release()

        result = call_operation(COMPARE, {})

        self.assertEqual(result["comparison_state"], "changes_found")
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["earlier_snapshot"]["library"], "clinvar-grch38")
        self.assertEqual(result["earlier_snapshot"]["library_version"], "2026-01-05")
        self.assertEqual(
            result["earlier_snapshot"]["finding_snapshot_id"], recorded["finding_snapshot"]["finding_snapshot_id"]
        )
        self.assertEqual(result["earlier_snapshot"]["library_retrieved_at"], EARLIER_RETRIEVED_AT)
        self.assertEqual(
            result["current_reading"],
            {
                "library": "clinvar-grch38",
                "library_version": "2026-02-02",
                "library_retrieved_at": LATER_RETRIEVED_AT,
                "finding_count": 6,
            },
        )
        self.assertEqual(
            result["change_counts"],
            {
                "reclassified": 2,
                "review_status_changed": 1,
                "context_changed": 0,
                "newly_matched": 1,
                "no_longer_matched": 1,
                "unchanged": 2,
            },
        )
        self.assertEqual(result["compared_fields"], ["clinical_significance", "review_status", "conditions", "genes", "genotype"])
        self.assertFalse(result["active_genome_index_changed_since_snapshot"])

        reclassified = {row["clinvar_id"]: row for row in result["reclassified"]}
        self.assertEqual(
            reclassified["9001000"]["from"],
            {"clinical_significance": "Uncertain_significance", "review_status": SINGLE_SUBMITTER},
        )
        self.assertEqual(
            reclassified["9001000"]["to"],
            {"clinical_significance": "Likely_pathogenic", "review_status": MULTIPLE_SUBMITTERS},
        )
        self.assertEqual(
            {key: reclassified["9001000"][key] for key in ("chrom", "pos", "ref", "alt", "rsid", "genotype", "genes")},
            {
                "chrom": "1",
                "pos": 1000,
                "ref": "A",
                "alt": "G",
                "rsid": "rs900001000",
                "genotype": "0/1",
                "genes": ["GENEA"],
            },
        )
        self.assertEqual(
            reclassified["9002000"]["from"],
            {"clinical_significance": "Pathogenic", "review_status": "reviewed_by_expert_panel"},
        )
        self.assertEqual(
            reclassified["9002000"]["to"],
            {
                "clinical_significance": "Conflicting_classifications_of_pathogenicity",
                "review_status": "criteria_provided,_conflicting_classifications",
            },
        )
        self.assertEqual(
            [(row["clinvar_id"], row["from"]["review_status"], row["to"]["review_status"]) for row in result["review_status_changed"]],
            [("9003000", SINGLE_SUBMITTER, MULTIPLE_SUBMITTERS)],
        )
        self.assertEqual(
            [(row["clinvar_id"], row["to"]) for row in result["newly_matched"]],
            [("9004000", {"clinical_significance": "Pathogenic", "review_status": SINGLE_SUBMITTER})],
        )
        self.assertEqual(
            [(row["clinvar_id"], row["conditions"], row["from"]) for row in result["no_longer_matched"]],
            [
                (
                    "9005000",
                    "Synthetic_condition_five",
                    {"clinical_significance": "Likely_benign", "review_status": SINGLE_SUBMITTER},
                )
            ],
        )
        self.assertEqual(result["pathogenic_classification_change_count"], 2)
        self.assertEqual(
            result["change_counts_by_evidence_group"]["reclassified"],
            [
                {"from": "clinvar_p_lp", "to": "clinvar_conflicting", "count": 1},
                {"from": "clinvar_vus", "to": "clinvar_p_lp", "count": 1},
            ],
        )

        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "evidence_present")
        self.assertEqual(envelope["answer_readiness"], "scoped_answer_only")
        self.assertEqual(envelope["guidance"], ["finding_changes_found:report_each_change_kind_with_its_evidence"])
        self.assertEqual(envelope["coverage"]["libraries"], [{"library": "clinvar-grch38", "state": "installed"}])
        self.assertEqual(
            envelope["next_actions"],
            [{"action": "record_finding_snapshot", "operation": RECORD,
              "params": {"source": "clinvar", "agi_id": runtime_context.active_agi_record()["agi_id"]}}],
        )

    def test_compare_before_any_snapshot_is_its_own_state(self) -> None:
        result = call_operation(COMPARE, {})

        self.assertEqual(result["comparison_state"], "no_earlier_snapshot")
        self.assertEqual(result["current_reading"]["library_version"], "2026-01-05")
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertEqual(envelope["guidance"], ["no_earlier_snapshot:record_finding_snapshot_before_refreshing_library"])
        self.assertEqual(envelope["next_actions"][0]["operation"], RECORD)

    def test_library_that_was_not_refreshed_is_reported_as_unchanged(self) -> None:
        call_operation(RECORD, {})

        result = call_operation(COMPARE, {})

        self.assertEqual(result["comparison_state"], "library_unchanged_since_snapshot")
        self.assertEqual(result["earlier_snapshot"]["library_version"], "2026-01-05")
        self.assertEqual(result["current_reading"]["library_version"], "2026-01-05")
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertEqual(
            envelope["guidance"], ["library_unchanged_since_snapshot:ask_user_to_refresh_library_before_comparing"]
        )
        self.assertEqual(
            envelope["next_actions"],
            [
                {
                    "action": "refresh_library",
                    "library": "clinvar-grch38",
                    "operation": "genomi.install",
                    "params": {"libraries": "clinvar-grch38"},
                    "install_command": "genomi install --libraries clinvar-grch38",
                }
            ],
        )

    def test_refresh_that_leaves_carried_records_alone_reports_no_changes(self) -> None:
        call_operation(RECORD, {})
        # A later release that differs only in its date and in a record this genome does not carry.
        release = EARLIER_RELEASE.read_text(encoding="utf-8").replace("fileDate=2026-01-05", "fileDate=2026-01-19")
        carried, uncarried = release.rsplit("Uncertain_significance", 1)
        self.install_clinvar_release(carried + "Pathogenic" + uncarried, retrieved_at="2026-01-20T08:00:00+00:00")

        result = call_operation(COMPARE, {})

        self.assertEqual(result["comparison_state"], "no_changes_found")
        self.assertEqual(result["coverage_state"], "in_scope_empty")
        self.assertEqual(result["earlier_snapshot"]["library_version"], "2026-01-05")
        self.assertEqual(result["current_reading"]["library_version"], "2026-01-19")
        self.assertEqual(
            result["change_counts"],
            {"reclassified": 0, "review_status_changed": 0, "context_changed": 0, "newly_matched": 0, "no_longer_matched": 0, "unchanged": 6},
        )
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_observed_in_consulted_scope")
        self.assertEqual(envelope["guidance"], ["no_changes_found:state_both_library_versions_compared"])

    def test_recording_again_on_the_same_library_version_keeps_one_snapshot(self) -> None:
        first = call_operation(RECORD, {})
        second = call_operation(RECORD, {})

        self.assertEqual(first["snapshot_state"], "snapshot_recorded")
        self.assertEqual(first["coverage_state"], "data_returned")
        self.assertEqual(first["finding_snapshot"]["library"], "clinvar-grch38")
        self.assertEqual(first["finding_snapshot"]["library_version"], "2026-01-05")
        self.assertEqual(first["finding_snapshot"]["finding_count"], 6)
        self.assertEqual(
            first["finding_counts_by_evidence_group"],
            {"clinvar_p_lp": 1, "clinvar_conflicting": 1, "clinvar_vus": 1, "clinvar_drug_response": 1, "clinvar_benign": 2},
        )
        self.assertEqual(first["tracked_sources"], ["clinvar", "alphagenome_avi"])
        self.assertEqual(
            [entry["source"] for entry in first["untracked_sources"]], ["pharmacogenomic_guidelines", "health_markers"]
        )
        self.assertEqual(second["snapshot_state"], "snapshot_already_recorded")
        self.assertEqual(second["finding_snapshot"], first["finding_snapshot"])
        store = snapshot_store.store_path(runtime_context.active_agi_record()["work_dir"])
        self.assertEqual(len(snapshot_store.list_snapshots(store, "clinvar")), 1)

    def test_snapshot_from_an_older_version_stays_comparable_after_recording_the_new_one(self) -> None:
        first = call_operation(RECORD, {})
        self.install_later_release()
        call_operation(RECORD, {})

        latest = call_operation(COMPARE, {})
        older_id = first["finding_snapshot"]["finding_snapshot_id"]

        self.assertEqual(latest["comparison_state"], "library_unchanged_since_snapshot")
        self.assertEqual([snapshot["finding_snapshot_id"] for snapshot in latest["other_finding_snapshots"]], [older_id])
        comparison, = (a for a in latest["evidence_envelope"]["next_actions"] if a["operation"] == COMPARE)
        self.assertEqual(comparison["params"]["finding_snapshot_id"], older_id)
        self.assertEqual(comparison["params"]["agi_id"], runtime_context.active_agi_record()["agi_id"])
        against_older = call_operation(comparison["operation"], comparison["params"])
        self.assertEqual(against_older["comparison_state"], "changes_found")
        self.assertEqual(against_older["earlier_snapshot"]["library_version"], "2026-01-05")
        self.assertEqual(against_older["current_reading"]["library_version"], "2026-02-02")

    def test_previous_release_skips_other_date_spelling_across_index_revisions(self) -> None:
        january = call_operation(RECORD, {})["finding_snapshot"]
        self.install_later_release()
        call_operation(RECORD, {})
        self.install_clinvar_release(
            LATER_RELEASE.read_text(encoding="utf-8").replace("2026-02-02", "20260202"),
            retrieved_at=LATER_RETRIEVED_AT,
        )
        self.assertEqual(call_operation(RECORD, {})["snapshot_state"], "snapshot_already_recorded")
        call_operation("genomi.parse_source", {"source": str(GENOME), "force": True})
        call_operation(RECORD, {})

        latest = call_operation(COMPARE, {})
        comparison, = (a for a in latest["evidence_envelope"]["next_actions"] if a["operation"] == COMPARE)
        self.assertEqual(comparison["params"]["finding_snapshot_id"], january["finding_snapshot_id"])
        older = call_operation(COMPARE, comparison["params"])
        self.assertEqual(older["comparison_state"], "changes_found")
        self.assertTrue(older["active_genome_index_changed_since_snapshot"])

    def test_change_lists_stop_at_limit_and_counts_stay_complete(self) -> None:
        call_operation(RECORD, {})
        self.install_later_release()

        result = call_operation(COMPARE, {"limit": 1})

        self.assertEqual(result["change_counts"]["reclassified"], 2)
        self.assertEqual(result["truncated_change_lists"], ["reclassified"])
        # Both reclassifications touch the pathogenic group, so position decides which row is kept.
        self.assertEqual([row["clinvar_id"] for row in result["reclassified"]], ["9001000"])
        self.assertIn("change_list_stopped_at_limit:read_next_change_page", result["evidence_envelope"]["guidance"])

    def test_genome_parsed_again_after_the_snapshot_is_flagged(self) -> None:
        call_operation(RECORD, {})
        call_operation("genomi.parse_source", {"source": str(GENOME), "force": True})

        result = call_operation(COMPARE, {})

        self.assertEqual(result["comparison_state"], "no_changes_found")
        self.assertTrue(result["active_genome_index_changed_since_snapshot"])
        self.assertEqual(result["change_counts"]["unchanged"], 6)
        self.assertIn(
            "active_genome_index_changed_since_snapshot:do_not_attribute_changes_to_library_alone",
            result["evidence_envelope"]["guidance"],
        )

    def test_presented_comparison_reads_headline_versions_and_every_change_row(self) -> None:
        call_operation(RECORD, {})
        self.install_later_release()

        presented = present_result(COMPARE, call_operation(COMPARE, {}))

        self.assertEqual(
            presented["headline"], "evidence_updates.compare_finding_snapshot: evidence_present · scoped_answer_only"
        )
        self.assertEqual(list(presented)[:2], ["headline", "evidence_envelope"])
        self.assertEqual(presented["comparison_state"], "changes_found")
        self.assertEqual(presented["earlier_snapshot"]["library_version"], "2026-01-05")
        self.assertEqual(presented["current_reading"]["library_version"], "2026-02-02")
        self.assertEqual(presented["change_counts"]["unchanged"], 2)
        self.assertEqual(len(presented["reclassified"]), 2)
        self.assertEqual(presented["reclassified"][0]["to"]["review_status"], MULTIPLE_SUBMITTERS)
        self.assertEqual(presented["no_longer_matched"][0]["from"]["clinical_significance"], "Likely_benign")
        self.assertEqual(
            [default["parameter"] for default in presented["defaults_applied"]], ["min_depth", "min_genotype_quality", "source", "limit"]
        )

    def test_untracked_source_is_out_of_scope(self) -> None:
        for operation in (RECORD, COMPARE):
            with self.subTest(operation=operation):
                result = call_operation(operation, {"source": "pharmacogenomic_guidelines"})

                self.assertEqual(result["status"], "out_of_scope_for_input")
                self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
                self.assertEqual(result["tracked_sources"], ["clinvar", "alphagenome_avi"])
                self.assertIn(
                    {"source": "pharmacogenomic_guidelines", "reason": "source_read_live_without_a_pinned_release"},
                    result["untracked_sources"],
                )
                self.assertEqual(result["evidence_envelope"]["guidance"], ["out_of_scope_for_input:use_tracked_sources"])

    def test_snapshot_id_that_was_never_recorded_is_refused(self) -> None:
        call_operation(RECORD, {})

        with self.assertRaises(OperationError) as raised:
            call_operation(COMPARE, {"finding_snapshot_id": "finding-snapshot-000000000000"})

        self.assertEqual(raised.exception.code, "needs_input")

    def test_revoked_session_cannot_record_or_compare(self) -> None:
        call_operation(RECORD, {})
        call_operation("active_genome_index.revoke_access")

        for operation in (RECORD, COMPARE):
            with self.subTest(operation=operation):
                with self.assertRaises(OperationError) as raised:
                    call_operation(operation, {})
                self.assertEqual(raised.exception.code, "active_genome_index_approval_required")


class SnapshotScopeTests(EvidenceUpdateTestCase):
    def test_snapshots_stay_with_the_genome_they_were_read_from(self) -> None:
        self.install_earlier_release()
        first_genome = self.parse(GENOME)
        recorded = call_operation(RECORD, {})
        second_genome = self.parse(OTHER_GENOME)

        compared = call_operation(COMPARE, {})

        self.assertNotEqual(first_genome["agi_id"], second_genome["agi_id"])
        self.assertEqual(compared["comparison_state"], "no_earlier_snapshot")
        self.assertEqual(compared["current_reading"]["finding_count"], 0)
        with self.assertRaises(OperationError) as raised:
            call_operation(COMPARE, {"finding_snapshot_id": recorded["finding_snapshot"]["finding_snapshot_id"]})
        self.assertEqual(raised.exception.code, "needs_input")
        first_store = snapshot_store.store_path(first_genome["work_dir"])
        self.assertTrue(first_store.resolve().is_relative_to(self.genomi_home.resolve() / first_genome["agi_id"]))
        self.assertEqual(len(snapshot_store.list_snapshots(first_store, "clinvar")), 1)
        self.assertEqual(snapshot_store.list_snapshots(snapshot_store.store_path(second_genome["work_dir"]), "clinvar"), [])

    def test_genome_carrying_no_clinvar_record_records_an_empty_baseline(self) -> None:
        self.install_earlier_release()
        self.parse(OTHER_GENOME)

        result = call_operation(RECORD, {})

        self.assertEqual(result["snapshot_state"], "snapshot_recorded")
        self.assertEqual(result["coverage_state"], "in_scope_empty")
        self.assertEqual(result["finding_snapshot"]["finding_count"], 0)
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_observed_in_consulted_scope")

    def test_missing_clinvar_library_blocks_recording_and_comparing(self) -> None:
        self.parse(GENOME)

        for operation in (RECORD, COMPARE):
            with self.subTest(operation=operation):
                result = call_operation(operation, {})

                self.assertEqual(result["status"], "requires_library_install")
                self.assertEqual(result["missing_library"]["library"], "clinvar-grch38")
                self.assertEqual(result["ask_user"]["install_command"], "genomi install --libraries clinvar-grch38")
                envelope = result["evidence_envelope"]
                self.assertEqual(envelope["finding_state"], "blocked_missing_library")
                self.assertEqual(envelope["answer_readiness"], "needs_user_install")
                self.assertEqual(envelope["guidance"], ["blocked_missing_library:ask_user_to_install"])
                self.assertEqual(envelope["coverage"]["libraries"][0]["state"], "missing")
        store = snapshot_store.store_path(runtime_context.active_agi_record()["work_dir"])
        self.assertEqual(snapshot_store.list_snapshots(store, "clinvar"), [])


class ClassificationComparisonTests(EvidenceUpdateTestCase):
    def test_older_mitochondrial_findings_accept_an_alias_and_require_the_same_locus(self):
        from genomi.capabilities.evidence_updates.comparison_scope import comparison_gap

        snapshot = {"library": "clinvar-grch38", "library_version": "2025-01-06"}
        allele = {"chrom": "M", "pos": 230, "ref": "C", "alt": "T"}
        previous = {"31": allele}
        reading = {
            "library": snapshot["library"], "library_version": "2026-01-05",
            "classifications": {"31": {**allele, "chrom": "MT"}},
        }
        self.assertIsNone(comparison_gap(snapshot, previous, reading, "sample"))
        for changed in ({"chrom": "Y"}, {"pos": 231}, {"ref": "G"}, {"alt": "G"}):
            with self.subTest(changed=changed):
                reading["classifications"]["31"] = {**allele, "chrom": "MT", **changed}
                self.assertEqual(comparison_gap(snapshot, previous, reading, "sample"), "variation_identity_mismatch")

    def test_decreased_penetrance_changes_the_label_without_losing_pathogenic_evidence(self):
        for label in ("Pathogenic", "Likely_pathogenic"):
            original = {"clinvar_id": "1", "clinical_significance": label, "review_status": SINGLE_SUBMITTER}
            qualified = {**original, "clinical_significance": label + ",_low_penetrance"}
            result = clinvar_changes.compare_classifications({"1": original}, {"1": qualified}, limit=5)
            self.assertEqual(result["change_counts"]["reclassified"], 1)
            self.assertEqual(result["pathogenic_classification_change_count"], 0)
            self.assertEqual(result["change_counts_by_evidence_group"]["reclassified"], [
                {"from": "clinvar_p_lp", "to": "clinvar_p_lp", "count": 1}
            ])
            self.assertEqual(result["reclassified"][0]["to"]["clinical_significance"], qualified["clinical_significance"])

    def test_renamed_conflicting_term_is_the_same_classification(self) -> None:
        earlier = {
            "1": {
                "clinvar_id": "1",
                "clinical_significance": "Conflicting_interpretations_of_pathogenicity",
                "review_status": "criteria_provided,_conflicting_classifications",
            }
        }
        current = {
            "1": {
                "clinvar_id": "1",
                "clinical_significance": "Conflicting_classifications_of_pathogenicity",
                "review_status": "criteria_provided,_conflicting_classifications",
            }
        }

        comparison = clinvar_changes.compare_classifications(earlier, current, limit=10)

        self.assertEqual(comparison["change_counts"]["unchanged"], 1)
        self.assertEqual(comparison["change_counts"]["reclassified"], 0)

    def test_change_rows_list_pathogenic_moves_before_benign_ones(self) -> None:
        def classification(clinvar_id: str, pos: int, significance: str) -> dict:
            return {
                "clinvar_id": clinvar_id,
                "chrom": "1",
                "pos": pos,
                "clinical_significance": significance,
                "review_status": SINGLE_SUBMITTER,
            }

        earlier = {
            "10": classification("10", 100, "Benign"),
            "20": classification("20", 200, "Uncertain_significance"),
            "30": classification("30", 300, "Likely_benign"),
        }
        current = {
            "10": classification("10", 100, "Likely_benign"),
            "20": classification("20", 200, "Benign"),
            "30": classification("30", 300, "Pathogenic"),
        }

        comparison = clinvar_changes.compare_classifications(earlier, current, limit=10)

        self.assertEqual([row["clinvar_id"] for row in comparison["reclassified"]], ["30", "20", "10"])
        self.assertEqual(comparison["pathogenic_classification_change_count"], 1)
