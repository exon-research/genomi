"""Synthetic MCP trajectories. Run with pytest -s to see wire costs."""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

from genomi.operations.registry import handlers_admin
from genomi.runtime.paths import genomi_data_root
from tests.support.personal_research import write_case
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_health_markers import _variant_row
from tests.test_rare_variants import ARRAY_HEADER, VCF_HEADER, RareVariantTestCase


class PersonalResearchTests(McpTrajectoryMixin, RareVariantTestCase):
    def prepare(self, count=150, installed=True, risk_label="Risk_factor"):
        write_case(Path("fixture.vcf"), genomi_data_root(), count=count, installed=installed, risk_label=risk_label)
        return self.tool("genomi.parse_source", source="fixture.vcf", genome_build="GRCh37")

    def test_separate_scans_preserve_evidence_with_bounded_cost(self):
        self.prepare()
        context = self.tool("genomi.describe_context")
        self.assertTrue(context["active_genome_index_access"]["approved"])
        self.assertEqual(context["active_genome_index"]["genome_build"], "GRCh37")
        self.tool("health_markers.scan_markers")
        scan = self.tool("clinvar.scan_candidates")
        print("Separate scans", self.costs)
        self.assertLess(self.costs[1][1], 3000)
        self.assertLess(self.costs[-1][1], 50_000)
        self.assertEqual(scan["summary"]["total_match_variants"], 151)
        for group in scan["candidates_by_evidence_group"]:
            self.assertEqual(group["emitted"], len(group["candidates"]))
            self.assertEqual(group["candidates"][0]["match_basis"], "exact_allele")
            self.assertTrue(group["candidates"][0]["clinvar_ids"])

    def test_broad_review_surfaces_independent_findings_in_one_call(self):
        self.prepare()
        self.tool("genomi.describe_context")
        review = self.tool("health_markers.review_genome")
        print("Broad review", self.costs)
        self.assertLess(sum(size for _, size in self.costs), 30_000)
        self.assertEqual(len(self.costs), 3)
        self.assertEqual(review["evidence_envelope"]["query_scope"]["agi_callset_scope"], "variant_sites_only")
        calls = {row["rsid"]: row for row in review["marker_calls"]}
        self.assertEqual(review["haplotype_calls"][0]["diplotype"], "ε4/ε4")
        self.assertEqual(review["haplotype_calls"][0]["assumption"], "rare_e1_haplotype_absent")
        self.assertEqual(calls["rs7412"]["call_state"], "not_covered")
        self.assertEqual(
            [calls[rs]["effect_allele_copies"] for rs in ("rs429358", "rs1333049", "rs7903146", "rs6025")], [2, 2, 1, 0]
        )
        self.assertTrue(all(row["sources"] for row in review["marker_evidence"]))
        self.assertEqual(review["clinvar"]["summary"]["total_match_variants"], 151)
        groups = {g["group"]: g for g in review["clinvar"]["candidates_by_evidence_group"]}
        self.assertEqual(groups["clinvar_conflicting"]["selected"], 51)
        self.assertTrue(groups["clinvar_p_lp"]["candidates"])
        self.assertTrue(groups["clinvar_risk_association_protective"]["candidates"])
        self.assertFalse(review["evidence_envelope"]["negative_inference"]["allowed"])
        self.assertIn("polygenic_scores", [item["scope"] for item in review["not_screened"]])

    def test_partial_coverage_includes_install_decision_and_marker_evidence(self):
        self.prepare(installed=False)
        review = self.tool("health_markers.review_genome")
        self.assertEqual(review["clinvar"]["status"], "requires_library_install")
        self.assertEqual(review["evidence_envelope"]["coverage"]["libraries"][0]["library"], "clinvar-grch37")
        self.assertEqual(review["evidence_envelope"]["answer_readiness"], "scoped_answer_only")
        self.assertEqual(review["haplotype_calls"][0]["e4_copies"], 2)

    def test_partial_review_preserves_marker_evidence_when_clinvar_is_truncated(self):
        self.prepare()
        path = genomi_data_root() / "resources/clinvar/GRCh37/clinvar.vcf.gz"
        path.write_bytes(path.read_bytes()[:-6])
        review = self.tool("health_markers.review_genome")
        self.assertEqual(review["status"], "partial")
        self.assertEqual(review["clinvar"]["status"], "source_unavailable")
        self.assertEqual(review["clinvar"]["reason"], "incomplete_clinvar_release")
        self.assertEqual(review["haplotype_calls"][0]["e4_copies"], 2)

    def test_missing_personal_context_and_malformed_approval(self):
        result = self.tool(
            "pharmacogenomics.review_medication", drug="clopidogrel", include_active_genome_index=True, error=True
        )
        self.assertEqual(result["status"], "missing_context")
        self.assertEqual(result["evidence_envelope"]["operation"], "pharmacogenomics.review_medication")
        self.assertEqual(result["evidence_envelope"]["next_actions"][0]["operation"], "genomi.describe_context")
        result = self.tool("active_genome_index.approve_access", approved_by_user="false", error=True)
        self.assertEqual(result["status"], "invalid_params")

    def test_failed_call_streak_belongs_to_one_session(self):
        for session in ("first", "second"):
            with mock.patch.dict(os.environ, GENOMI_SESSION_ID=session):
                for _ in range(2):
                    error = self.tool("ancestry.similarity", error=True)
                self.assertEqual(error["identical_failed_call_count"], 2)
                self.assertEqual(error["status"], "unknown_operation")
                self.assertIn("ancestry.project_pca", error["available_operations"])

    def test_invalid_install_selection_stops_before_any_update(self):
        self._install_libraries.stop()
        with (
            mock.patch.object(handlers_admin, "_runtime_update_step") as update,
            mock.patch.object(handlers_admin, "_reconcile_host_skill_links_step") as links,
        ):
            result = self.tool("genomi.install", libraries="invented-library", response_profile="expert", error=True)
        self.assertEqual(result["status"], "invalid_params")
        self.assertEqual((update.call_count, links.call_count), (0, 0))
        self.assertEqual(self.tool("genomi.describe_context")["active_response_profile"]["source"], "default")

    def test_reported_cancer_variant_requires_sample_support(self):
        self._install_clinvar(build="GRCh37")
        self._parse("genome_fixture.txt", ARRAY_HEADER + "i2\t13\t32340400\t--\n", build="GRCh37")
        result = self.tool("active_genome_index.classify_genotype_support", chrom="13", pos=32340400, ref="C", alt="T")
        self.assertEqual(result["support_status"], "no_call")

    def test_sampled_intake_requires_full_reparse(self):
        self.prepare(count=3, installed=False)
        Path("subset.vcf").write_text(
            VCF_HEADER + _variant_row("1", 101, "A", "T", "0/1") + _variant_row("19", 45411941, "T", "C", "1/1")
        )
        parsed = self.tool("genomi.parse_source", source="subset.vcf", genome_build="GRCh37", max_records=1)
        self.assertEqual(parsed["active_genome_index"]["active_genome_index_readiness"]["agi_record_limit"], 1)
        self.assertEqual(parsed["next_actions"][0]["action"], "parse_complete_source")
        blocked = self.tool("health_markers.review_genome", error=True)
        self.assertEqual(blocked["status"], "active_genome_index_incomplete")
        self.assertEqual(blocked["evidence_envelope"]["next_actions"][0]["operation"], "genomi.parse_source")
        for name, params in (
            ("active_genome_index.classify_region_callability", {"region": "1:101-101"}),
            ("variant.resolve", {"chrom": "19", "pos": 45411941}),
            ("active_genome_index.classify_genotype_support", {"chrom": "1", "pos": 101, "ref": "A", "alt": "T"}),
            ("active_genome_index.classify_genotype_support",
             {"alleles": [{"chrom": "1", "pos": 101, "ref": "A", "alt": "T"}]}),
        ):
            result = self.tool(name, error=True, **params)
            self.assertEqual(result["status"], "active_genome_index_incomplete")
            self.assertEqual(result["agi_record_limit"], 1)
        self.tool("genomi.parse_source", source="subset.vcf", genome_build="GRCh37")
        self.assertEqual(self.tool("health_markers.review_genome")["haplotype_calls"][0]["e4_copies"], 2)

    def test_context_reads_only_the_approved_snapshot(self):
        from genomi.runtime.context import agi_records

        parsed = self.prepare(count=2)
        self.assertEqual(parsed["next_actions"][0]["action"], "read_skill")
        with mock.patch.object(
            agi_records, "active_genome_index_readiness", wraps=agi_records.active_genome_index_readiness
        ) as readiness:
            approved = self.tool("genomi.describe_context")
            self.assertEqual(readiness.call_count, 1)
            self.tool("active_genome_index.revoke_access")
            metadata = self.tool("genomi.describe_context")
            self.assertEqual(metadata["active_agi_id"], approved["active_agi_id"])
            self.assertFalse(metadata["active_genome_index_access"]["approved"])
            self.assertEqual(readiness.call_count, 1)
            self.tool("active_genome_index.select_user", user_id=approved["active_user_id"])
            self.tool("active_genome_index.list")
            self.assertEqual(readiness.call_count, 1)
            blocked = self.tool("health_markers.review_genome", error=True)
            self.assertEqual(blocked["evidence_envelope"]["next_actions"][0]["action"], "ask_user_for_session_approval")

    def test_discordant_and_unconfirmed_genotypes(self):
        for i, (rows, state) in enumerate(
            [
                (_variant_row("19", 44908684, "A", "C", "1/1"), "unexpected_alleles"),
                (
                    _variant_row("19", 44908684, "T", "C", "1/1") + _variant_row("19", 44908684, "T", "C", "0/0"),
                    "no_call",
                ),
                ("19\t44908684\t.\tT\tC\t50\tPASS\t.\tGT\t1/1\n", "low_quality_genotype"),
                (
                    _variant_row("19", 44908684, "T", "C", "1/1") + _variant_row("19", 44908684, "T", "C", "0/1"),
                    "no_call",
                ),
            ]
        ):
            with self.subTest(state=state):
                self._parse(f"input{i}.vcf", VCF_HEADER + rows)
                scan = self.tool("health_markers.scan_markers", domain_ids=["alzheimer_disease_apoe"])
                self.assertEqual(scan["marker_calls"][0]["call_state"], state)
                self.assertEqual(scan["haplotype_calls"][0]["unresolved_reason"], "defining_markers_not_genotyped")
                self.assertEqual(scan["evidence_envelope"]["answer_readiness"], "cannot_answer_yet")

    def test_duplicate_array_probes_require_resolution(self):
        self._parse(
            "genome_fixture.txt", ARRAY_HEADER + "rs429358\t19\t45411941\tCC\nrs429358\t19\t45411941\tTT\n",
            build="GRCh37",
        )
        review = self.tool("health_markers.review_genome")
        call = next(row for row in review["marker_calls"] if row["rsid"] == "rs429358")
        self.assertEqual(call["conflicting_genotypes"], ["C/C", "T/T"])
        self.assertEqual(review["evidence_envelope"]["answer_readiness"], "cannot_answer_yet")

    def test_clinvar_risk_alleles_keep_their_own_classifications(self):
        self.prepare(count=3, risk_label="Uncertain_significance/Uncertain_risk_allele")
        review = self.tool("health_markers.review_genome")
        groups = {g["group"]: g for g in review["clinvar"]["candidates_by_evidence_group"]}
        for group in ("clinvar_vus", "clinvar_risk_association_protective"):
            self.assertEqual(
                groups[group]["candidates"][0]["clinical_significance"],
                ["Uncertain_significance/Uncertain_risk_allele"],
            )

    def test_matching_clinvar_record_cannot_settle_conflicting_calls(self):
        self.prepare(count=0)
        Path("discordant.vcf").write_text(
            VCF_HEADER + _variant_row("19", 45411941, "T", "C", "1/1") + _variant_row("19", 45411941, "T", "C", "0/0")
        )
        self.tool("genomi.parse_source", source="discordant.vcf", genome_build="GRCh37")
        review = self.tool("health_markers.review_genome")
        row = review["clinvar"]["candidates_by_evidence_group"][0]["candidates"][0]
        self.assertEqual(row["genotype_support"], "unknown")
        self.assertEqual(row["conflicting_genotypes"], ["C/C", "T/T"])
        self.assertEqual(review["haplotype_calls"][0]["unresolved_reason"], "defining_markers_not_genotyped")

    def test_follow_up_pairs_only_supplied_measurements_with_the_selected_genome(self):
        self.prepare(count=3)
        review = self.tool("health_markers.review_genome")
        action = next(a for a in review["evidence_envelope"]["next_actions"] if "analytes" in a)
        self.assertIn("hemoglobin_a1c", action["analytes"])
        measurement = {"analyte": "hemoglobin_a1c", "date": "2024-05-02", "value": 5.6, "unit": "%"}
        result = self.tool(
            action["operation"],
            measurements=[
                measurement,
                {"analyte": "vitamin_d", "date": "2024-05-02", "value": 30, "unit": "ng/mL"},
            ],
        )
        (pairing,) = result["pairings"]
        self.assertEqual({key: pairing[key] for key in measurement}, measurement)
        self.assertEqual(result["genotypes"][0]["markers"][0]["effect_allele_copies"], 1)
        self.assertEqual(result["refused_measurements"][0]["analyte"], "vitamin_d")
        self.assertTrue(result["sources"])

    def test_focused_reading_budget(self):
        root = Path(__file__).resolve().parents[1]
        documents = [
            root / "SKILL.md",
            *(root / "skills" / name / "SKILL.md" for name in ("genomic-inquiry", "health-markers", "clinvar")),
        ]
        sizes = [path.stat().st_size for path in documents]
        print("Guidance bytes", sizes)
        self.assertLess(sizes[0], 9000)
        self.assertLess(sum(sizes), 28000)

    def test_multi_sample_input_cannot_be_reported_as_one_person(self):
        Path("multiple.vcf").write_text(
            VCF_HEADER.replace("SAMPLE1", "SAMPLE1\tSAMPLE2")
            + "19\t45411941\t.\tT\tC\t50\tPASS\t.\tGT:DP:GQ\t0/0:20:60\t1/1:50:80\n"
        )
        self.tool("genomi.parse_source", source="multiple.vcf", genome_build="GRCh37")
        for operation, params in (
            ("health_markers.scan_markers", {}),
            ("health_markers.review_genome", {}),
            ("active_genome_index.classify_genotype_support",
             {"chrom": "19", "pos": 45411941, "ref": "T", "alt": "C"}),
            ("active_genome_index.classify_genotype_support",
             {"alleles": [{"chrom": "19", "pos": 45411941, "ref": "T", "alt": "C"}]}),
            ("active_genome_index.classify_region_callability", {"region": "19:45411941-45411941"}),
            ("variant.resolve", {"chrom": "19", "pos": 45411941, "ref": "T", "alt": "C"}),
            ("ancestry.check_sample_overlap", {}),
            ("pharmacogenomics.preflight_pharmcat", {}),
        ):
            result = self.tool(operation, error=True, **params)
            self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
            self.assertEqual(result["agi_sample_count"], 2)
            self.assertEqual(result["evidence_envelope"]["next_actions"][0]["action"], "request_single_sample_source")

    def test_follow_up_uses_returned_selection_to_inspect_one_group(self):
        self.prepare()
        review = self.tool("health_markers.review_genome")
        group = next(
            row for row in review["clinvar"]["candidates_by_evidence_group"] if row["group"] == "clinvar_conflicting"
        )
        self.assertEqual(group["emitted"], 6)
        action = group["how_to_select"]
        focused = self.tool(action["operation"], **action["params"])
        (selected,) = focused["candidates_by_evidence_group"]
        self.assertEqual(selected["group"], group["group"])
        self.assertEqual(selected["emitted"], 51)
        self.assertEqual(selected["selected"], group["selected"])
        self.assertIn("19-45411941-T-C", [row["variant"] for row in selected["candidates"]])

    def test_assumed_build_conflict_stops_before_clinvar_and_recovers(self):
        write_case(Path("fixture.vcf"), genomi_data_root(), count=3)
        assumed = self.tool("genomi.parse_source", source="fixture.vcf")
        self.assertEqual(assumed["warnings"][0]["assumed_genome_build"], "GRCh38")
        with mock.patch("genomi.operations.registry.handlers_health_markers.scan_agi_candidates") as scan:
            review = self.tool("health_markers.review_genome")
            scan.assert_not_called()
        self.assertEqual(review["clinvar"]["reason"], "genome_build_mismatch_suspected")
        self.assertEqual(review["evidence_envelope"]["answer_readiness"], "cannot_answer_yet")
        action, = review["evidence_envelope"]["next_actions"]
        self.assertEqual(action["params"]["genome_build"], "GRCh37")
        self.tool(action["operation"], source="fixture.vcf", **action["params"])
        corrected = self.tool("health_markers.review_genome")
        self.assertEqual(corrected["genome_build"], "GRCh37")
        self.assertEqual(corrected["clinvar"]["summary"]["total_match_variants"], 4)
