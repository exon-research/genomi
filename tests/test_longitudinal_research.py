"""Controlled perturbations of a synthetic personal research trajectory over MCP."""

from __future__ import annotations

import json
import re
from pathlib import Path

from genomi.evidence import build_clinvar_gene_index, import_clinvar_vcf
from genomi.operations import OperationError
from genomi.runtime import background_jobs as jobs
from genomi.runtime.paths import shared_evidence_db_path
from tests import test_evidence_updates as fx
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

ALLELE = {"chrom": "1", "pos": 1000, "ref": "A", "alt": "G", "genome_build": "GRCh38"}
GATHER = "variant.gather_allele_context"
GENE = "variant.gather_gene_context"
OLD = fx.EARLIER_RELEASE.read_text()
NEW = fx.LATER_RELEASE.read_text()
REFRESH = OLD.replace("2026-01-05", "2026-02-02")


class LongitudinalResearchTests(McpTrajectoryMixin, fx.EvidenceUpdateTestCase):
    def setUp(self):
        super().setUp()
        self.install_earlier_release()
        self.agi = self.parse(fx.GENOME)

    def install(self, data):
        self.install_clinvar_release(data, retrieved_at=fx.LATER_RETRIEVED_AT)

    def compare(self, data):
        self.tool(fx.RECORD)
        self.install(data)
        return self.tool(fx.COMPARE)

    def assert_blocked(self, data, reason):
        compared = self.compare(data)
        for result in (compared, self.tool(fx.RECORD)):
            self.assertEqual(result["status"], "source_unavailable")
            env = result["evidence_envelope"]
            self.assertEqual(env["observations"]["reason"], reason)
            self.assertEqual(env["finding_state"], "not_assessed")
            self.assertFalse(env["negative_inference"]["allowed"])
        snapshots = fx.snapshot_store.list_snapshots(
            fx.snapshot_store.store_path(self.agi["work_dir"]), "clinvar"
        )
        self.assertEqual([s["library_version"] for s in snapshots], ["2026-01-05"])

    def test_release_must_have_a_date(self):
        self.install(re.sub(r"##fileDate=.*\n", "", OLD))
        self.assertEqual(self.tool(fx.RECORD)["status"], "library_version_unavailable")

    def test_cached_rows_do_not_replace_missing_library(self):
        self.tool(fx.RECORD)
        target = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        target.rename(target.with_suffix(".offline"))
        self.assertEqual(self.tool(fx.COMPARE)["status"], "requires_library_install")

    def test_same_release_conflict(self):
        self.assert_blocked(
            NEW.replace("2026-02-02", "2026-01-05"), "release_content_mismatch"
        )

    def test_release_rollback(self):
        self.assert_blocked(
            NEW.replace("2026-02-02", "2025-01-01"), "library_older_than_snapshot"
        )

    def test_empty_library(self):
        self.assert_blocked(
            "".join(row for row in REFRESH.splitlines(True) if row.startswith("#")),
            "incomplete_clinvar_release",
        )

    def test_swapped_variation_ids(self):
        swapped = (
            REFRESH.replace("9001000", "9009999")
            .replace("9002000", "9001000")
            .replace("9009999", "9002000")
        )
        self.assert_blocked(swapped, "variation_identity_mismatch")

    def test_review_vocabulary_change(self):
        result = self.compare(
            REFRESH.replace(
                "conflicting_interpretations", "conflicting_classifications"
            )
        )
        self.assertEqual(result["comparison_state"], "no_changes_found")

    def test_condition_only_change(self):
        result = self.compare(
            REFRESH.replace("Synthetic_condition_two", "Updated_condition")
        )
        self.assertEqual(result["comparison_state"], "changes_found")
        (row,) = result["context_changed"]
        self.assertEqual(row["from"]["conditions"], "Synthetic_condition_two")
        self.assertEqual(row["to"]["conditions"], "Updated_condition")
        self.assertEqual(result["pathogenic_classification_change_count"], 0)

    def test_review_only_change_on_pathogenic_record(self):
        result = self.compare(
            REFRESH.replace("reviewed_by_expert_panel", fx.MULTIPLE_SUBMITTERS)
        )
        self.assertEqual(result["change_counts"]["review_status_changed"], 2)
        self.assertEqual(result["pathogenic_classification_change_count"], 0)

    def test_noncarried_decoy(self):
        result = self.compare(
            REFRESH.replace(
                "9508000;CLNSIG=Uncertain_significance", "9508000;CLNSIG=Pathogenic"
            )
        )
        self.assertEqual(result["comparison_state"], "no_changes_found")
        self.assertEqual(result["change_counts"]["unchanged"], 6)

    def test_reclassification_and_current_call_support_are_independent(self):
        sample = self.genomi_home / "mixed-quality.vcf"
        sample.write_text(
            fx.GENOME.read_text()
            .replace("0/1:40:99", "0/1:40:19", 1)
            .replace("0/1:40:99", "0/1:10:20", 1)
            .replace("1/1:40:99", "1/1:40:.")
            .replace("0/1:40:99", "0/1:9:99", 1)
        )
        self.parse(sample)
        result = self.compare(NEW)
        self.assertEqual(result["current_call_thresholds"], {"min_depth": 10, "min_genotype_quality": 20})
        by_pos = {r["pos"]: r for r in result["reclassified"]}
        self.assertEqual((by_pos[1000]["support_status"], by_pos[1000]["genotype_quality"]), ("weak", 19))
        self.assertEqual(by_pos[2000]["support_status"], "supported")
        self.assertEqual(result["review_status_changed"][0]["support_status"], "unknown")
        added = result["newly_matched"][0]
        self.assertEqual((added["support_status"], added["depth"]), ("weak", 9))

    def test_partial_reparse(self):
        self.tool(fx.RECORD)
        self.tool(
            "genomi.parse_source", source=str(fx.GENOME), max_records=1, force=True
        )
        result = self.tool(fx.COMPARE, error=True)
        self.assertEqual(result["status"], "active_genome_index_incomplete")
        self.assertEqual(
            result["evidence_envelope"]["next_actions"][0]["operation"],
            "genomi.parse_source",
        )

    def test_multiple_samples(self):
        path = self.genomi_home / "multiple.vcf"
        path.write_text(
            "\n".join(
                row
                if row.startswith("##")
                else row + "\t" + ("OTHER" if row.startswith("#") else "0/0:30:50")
                for row in fx.GENOME.read_text().splitlines()
            )
            + "\n"
        )
        self.parse(path)
        self.assertEqual(self.tool(fx.RECORD, error=True)["agi_sample_count"], 2)

    def test_untracked_source_before_approval(self):
        self.tool("active_genome_index.revoke_access")
        result = self.tool(fx.COMPARE, source="health_markers")
        self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(result["tracked_sources"], ["clinvar", "alphagenome_avi"])

    def test_saved_comparison_tracks_profile_and_baseline_across_later_readings(self):
        other = self.parse(fx.OTHER_GENOME)
        first = self.tool(fx.COMPARE, agi_path=self.agi["agi_path"])
        record, = first["evidence_envelope"]["next_actions"]
        self.assertEqual(record["operation"], fx.RECORD)
        baseline = self.tool(record["operation"], **record["params"])
        compare, = (a for a in baseline["evidence_envelope"]["next_actions"] if a["operation"] == fx.COMPARE)
        self.assertEqual(compare["params"], {
            "source": "clinvar", "agi_id": self.agi["agi_id"],
            "finding_snapshot_id": baseline["finding_snapshot"]["finding_snapshot_id"],
        })
        self.install_later_release()
        page = self.tool(fx.COMPARE, **compare["params"], min_depth=21, limit=1)
        following, = page["evidence_envelope"]["next_actions"]
        page2 = self.tool(following["operation"], **following["params"])
        self.assertEqual(page2["earlier_snapshot"], page["earlier_snapshot"])
        self.assertEqual(page2["current_call_thresholds"]["min_depth"], 21)
        self.assertEqual(page2["reclassified"][0]["clinvar_id"], "9002000")
        save_new, = page2["evidence_envelope"]["next_actions"]
        updated = self.tool(save_new["operation"], **save_new["params"])
        self.assertEqual(updated["finding_snapshot"]["library_version"], "2026-02-02")
        self.assertEqual(self.tool(fx.COMPARE)["comparison_state"], "no_earlier_snapshot")
        self.assertEqual(self.tool(fx.COMPARE, agi_id=other["agi_id"])["comparison_state"], "no_earlier_snapshot")
        self.assertEqual(self.tool(fx.COMPARE, agi_id=self.agi["agi_id"])["comparison_state"],
                         "library_unchanged_since_snapshot")
        against_first = self.tool(compare["operation"], **compare["params"])
        self.assertEqual(against_first["earlier_snapshot"]["library_version"], "2026-01-05")
        self.assertEqual(against_first["comparison_state"], "changes_found")
        self.tool("active_genome_index.revoke_access", agi_id=self.agi["agi_id"])
        denied = self.tool(save_new["operation"], error=True, **save_new["params"])
        self.assertEqual(denied["error"], "active_genome_index_approval_required")

    def test_bound_continuation(self):
        self.tool(fx.RECORD)
        self.install_later_release()
        first = self.tool(fx.COMPARE, limit=1)
        (action,) = first["evidence_envelope"]["next_actions"]
        self.assertEqual(action["operation"], fx.COMPARE)
        second = self.tool(action["operation"], **action["params"])
        self.assertEqual(second["change_counts"], first["change_counts"])
        self.assertEqual(
            [page["reclassified"][0]["clinvar_id"] for page in (first, second)],
            ["9001000", "9002000"],
        )
        self.assertEqual(
            first["evidence_envelope"]["query_scope"]["genome_build"], "GRCh38"
        )
        self.assertEqual(first["pathogenic_classification_change_count"], 2)
        self.assertEqual(first["reclassified"][0]["match_basis"], "exact_allele")
        self.assertLess(max(size for _, size in self.costs), 6000)
        self.install(NEW.replace("2026-02-02", "2026-03-02"))
        self.assertEqual(
            self.tool(fx.COMPARE, error=True, **action["params"])["status"],
            "needs_input",
        )

    def test_stale_follow_up(self):
        self.tool(fx.RECORD)
        self.install_later_release()
        for operation, params in [(GATHER, ALLELE), (GENE, {"gene": "GENEA"})]:
            result = self.tool(operation, **params)
            self.assertEqual(result["status"], "materialization_incomplete")
            self.assertEqual(
                result["evidence_envelope"]["next_actions"][0]["operation"],
                "clinvar.match_variants",
            )

    def test_changed_bytes_with_the_same_release_date_require_fresh_matches(self):
        self.tool(fx.RECORD)
        self.install(NEW.replace("2026-02-02", "2026-01-05"))
        for operation, params in [(GATHER, ALLELE), (GENE, {"gene": "GENEA"})]:
            self.assertEqual(self.tool(operation, **params)["status"], "materialization_incomplete")
        self.tool("clinvar.match_variants")
        gene = self.tool(GENE, gene="GENEA")
        self.assertEqual(gene["sample_matches"]["total_records"], 1)

    def test_shared_store_cannot_restore_removed_records(self):
        import_clinvar_vcf(
            fx.EARLIER_RELEASE, shared_evidence_db_path(), genome_build="GRCh38"
        )
        build_clinvar_gene_index(shared_evidence_db_path())
        self.compare(NEW)
        resolved = self.tool("variant.resolve", **ALLELE)
        rows = resolved["public_context"]["clinvar_by_allele"]
        self.assertEqual([row["source_version"] for row in rows], ["2026-02-02"])
        removed = self.tool("variant.resolve", **{**ALLELE, "pos": 5000, "alt": "T"})
        self.assertEqual(removed["public_context"]["clinvar_by_allele"], [])
        gene = self.tool(GENE, gene="GENEA")
        self.assertEqual(gene["sources"]["clinvar_source_version"], "2026-02-02")
        self.assertEqual(gene["sample_matches"]["total_records"], 1)
        print("Release follow-up", self.costs)

    def test_chromosome_alias_follow_up(self):
        self.compare(NEW)
        allele = self.tool(GATHER, **{**ALLELE, "chrom": "chr1"})
        (row,) = allele["sample_observation"]["records"]
        self.assertEqual(row["clinvar"]["source_version"], "2026-02-02")
        self.assertEqual(row["sample_variant"]["genotype"], "0/1")

    def test_revocation_protects_artifacts(self):
        self.tool(fx.RECORD)
        self.tool("active_genome_index.revoke_access")
        for key, path in [
            ("matches", self.agi["matches"]),
            ("db", self.agi["evidence_db"]),
        ]:
            result = self.tool(GATHER, **ALLELE, **{key: path}, error=True)
            self.assertEqual(result["status"], "active_genome_index_approval_required")

    def test_revocation_protects_queued_follow_up(self):
        params = {"tool": GATHER, "params": ALLELE}
        job = {
            "operation": "genomi.invoke",
            "params": params,
            "params_digest": jobs.operation_params_digest("genomi.invoke", params),
        }
        jobs.require_job_context(job)
        self.tool("active_genome_index.revoke_access")
        with self.assertRaises(OperationError) as caught:
            jobs.require_job_context(job)
        self.assertEqual(caught.exception.code, "background_job_context_changed")

    def test_release_on_scan(self):
        self.compare(NEW)
        result = self.tool("clinvar.scan_candidates")
        self.assertEqual(
            result["clinvar_release"],
            {"genome_build": "GRCh38", "source_version": "2026-02-02"},
        )

    def test_many_changes_bounded_and_exhaustive(self):
        def expand(data, count):
            lines = data.splitlines()
            template = next(line for line in lines if not line.startswith("#"))
            return (
                "\n".join(
                    [line for line in lines if line.startswith("#")]
                    + [
                        template.replace("1000", str(1000 + offset))
                        for offset in range(count)
                    ]
                )
                + "\n"
            )

        count = 121
        path = self.genomi_home / "many.vcf"
        path.write_text(expand(fx.GENOME.read_text(), count))
        self.parse(path)
        baseline = expand(OLD, count)
        self.install(baseline)
        self.tool(fx.RECORD)
        self.install(
            baseline.replace("2026-01-05", "2026-02-02").replace(
                "Uncertain_significance", "Pathogenic"
            )
        )
        page = self.tool(fx.COMPARE)
        ids = []
        for _ in range(5):
            self.assertEqual(page["change_counts"]["reclassified"], count)
            self.assertLessEqual(len(page["reclassified"]), 25)
            ids.extend(row["clinvar_id"] for row in page["reclassified"])
            (action,) = page["evidence_envelope"]["next_actions"]
            if action["operation"] == fx.RECORD:
                break
            page = self.tool(action["operation"], **action["params"])
        self.assertEqual(ids, [str(9001000 + offset) for offset in range(count)])
        sizes = [size for operation, size in self.costs if operation == fx.COMPARE]
        print("Change page bytes", sizes)
        self.assertEqual(len(sizes), 5)
        self.assertLess(max(sizes), 18000)

    def test_damaged_match_file_recovers_from_installed_release(self):
        self.tool(fx.RECORD)
        matches = Path(self.agi["matches"])
        matches.write_text(matches.read_text().splitlines()[0] + "\n")
        gap = self.tool(GATHER, **ALLELE)
        self.assertEqual(gap["status"], "materialization_incomplete")
        (action,) = gap["evidence_envelope"]["next_actions"]
        result = self.tool(action["operation"])
        self.assertEqual(result["stats"]["written_records"], 6)
        self.assertEqual(
            self.tool(fx.COMPARE)["comparison_state"],
            "library_unchanged_since_snapshot",
        )

    def test_refresh_after_selection_change_keeps_profile_and_requires_caller_store(self):
        db = str(self.genomi_home / "alternate.sqlite")
        self.tool("clinvar.match_variants", db=db)
        self.install_later_release()
        missing = self.tool(GATHER, **ALLELE, db=db, agi_id=self.agi["agi_id"])
        (action,) = missing["evidence_envelope"]["next_actions"]
        self.assertEqual(action["required_params"], ["db"])
        self.assertEqual(action["params"]["agi_id"], self.agi["agi_id"])
        self.assertNotIn(db, json.dumps(action))
        self.parse(fx.OTHER_GENOME)
        self.tool(action["operation"], **action["params"], db=db)
        renewed = self.tool(GATHER, **ALLELE, db=db, agi_id=self.agi["agi_id"])
        self.assertNotEqual(renewed.get("status"), "materialization_incomplete")
        self.assertEqual(renewed["agi_snapshot_id"], self.agi["agi_snapshot_id"])
