from __future__ import annotations

import gzip
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexReader,
    create_active_genome_index,
    default_agi_path,
)
from genomi.capabilities.ancestry import policy as ancestry_policy
from genomi.capabilities.ancestry import panel_build, reference_panels
from genomi.capabilities.ancestry import source_context as ancestry_source_context
from genomi.operations import OperationError, call_operation, list_operations
from genomi.runtime import context as runtime_context
from genomi.runtime.liftover import chain_file_path, get_liftover
from tests.support.capabilities.ancestry_panel import write_synthetic_panel


class AncestryCapabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._home_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._home_tmp.cleanup)
        self.genomi_home = Path(self._home_tmp.name) / "genomi-home"
        self._env = mock.patch.dict(
            os.environ,
            {
                "GENOMI_HOME": str(self.genomi_home),
                "GENOMI_CONTEXT": "",
                "GENOMI_SESSION_ID": "",
                "GENOMI_MCP_BACKGROUND": "0",
                **{name: "" for name in runtime_context.AGENT_SESSION_ENVS},
            },
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_public_metadata_tools_do_not_require_personal_approval(self) -> None:
        panels = call_operation("ancestry.list_reference_panels")
        source_context = call_operation("ancestry.build_source_context")

        self.assertEqual(panels["status"], "completed")
        self.assertFalse(panels["panels"][0]["installed"])
        self.assertEqual(
            set(panels["panels"][0]),
            {
                "panel_id",
                "title",
                "library",
                "installed",
                "status",
                "genome_build",
                "method",
                "documented_source_sample_count",
                "phase3_unrelated_sample_count",
                "sample_count",
                "marker_count",
                "component_count",
                "source_urls",
                "label_definitions",
                "limitations",
                "install_command",
            },
        )
        self.assertIn("internationalgenome.org", panels["panels"][0]["source_urls"]["igsr_collection"])
        self.assertEqual(source_context["status"], "completed")
        self.assertEqual(
            [item["genome_build"] for item in source_context["supported_genome_builds"]],
            list(ancestry_policy.SUPPORTED_BUILDS),
        )
        self.assertEqual(
            [item["genome_build"] for item in source_context["reference_panels"]],
            list(ancestry_policy.SUPPORTED_BUILDS),
        )
        self.assertEqual(
            source_context["overlap_policy"],
            ancestry_policy.overlap_thresholds(),
        )
        self.assertIn("reference-panel similarity", " ".join(source_context["limitations"]))

    def test_private_tools_require_approval_for_existing_active_context(self) -> None:
        vcf = Path(self._home_tmp.name) / "sample.vcf"
        runtime_context.set_active_agi_from_source(
            vcf,
            status="parsed",
            agi_path=vcf.with_suffix(".sqlite"),
            genome_build="GRCh38",
        )

        with self.assertRaises(OperationError) as raised:
            call_operation("ancestry.estimate_population_context")
        self.assertEqual(raised.exception.code, "active_genome_index_approval_required")

    def test_private_tools_require_approval_for_unregistered_explicit_agi_path(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation(
                "ancestry.estimate_population_context",
                {"agi_path": str(Path(self._home_tmp.name) / "sample.sqlite")},
            )

        self.assertEqual(raised.exception.code, "active_genome_index_approval_required")

    def test_discovery_registers_all_ancestry_handlers(self) -> None:
        tools = {tool["name"]: tool for tool in list_operations(capability="ancestry")}

        self.assertEqual(
            set(tools),
            {
                "ancestry.list_reference_panels",
                "ancestry.build_source_context",
                "ancestry.check_sample_overlap",
                "ancestry.project_pca",
                "ancestry.estimate_population_context",
            },
        )
        self.assertEqual(tools["ancestry.estimate_population_context"]["annotations"]["discoveryRole"], "entry_tool")
        self.assertEqual(
            tools["ancestry.check_sample_overlap"]["annotations"]["dependencyContract"]["installedLibraries"],
            list(ancestry_policy.PANEL_LIBRARIES),
        )

    def test_synthetic_panel_overlap_projection_and_group_ordering(self) -> None:
        markers = self._install_synthetic_panel(marker_count=8)
        vcf = self._write_indexed_vcf("sample_full.vcf", markers, usable_count=8)

        with self._tiny_thresholds():
            result = call_operation(
                "ancestry.estimate_population_context",
                {"agi_path": str(default_agi_path(vcf))},
            )

        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["personal_context"]["uses_personal_dna"])
        self.assertEqual(result["sample_qc"]["usable_marker_count"], 8)
        self.assertEqual(result["sample_qc"]["missing_marker_count"], 0)
        self.assertEqual(result["sample_qc"]["marker_overlap_quality"], "high")
        self.assertIsNotNone(result["pca_projection"])
        nearest_samples = result["pca_projection"]["nearest_reference_samples"]
        self.assertEqual(nearest_samples[0]["superpopulation"], "EUR")
        nearest_labels = [group["label"] for group in result["nearest_reference_groups"][:3]]
        self.assertIn("CEU", nearest_labels)
        self.assertIn("EUR", nearest_labels)
        self.assertIn("reference cluster", result["interpretation"]["summary"])
        self.assertTrue(result["interpretation"]["not_identity"])
        self.assertEqual(result["interpretation"]["language_boundary"], ancestry_source_context.BOUNDARY_NOTE)

    def test_partial_marker_overlap_projects_onto_the_full_panel_scale(self) -> None:
        # A genome that matches the EUR reference samples at every marker it
        # has must land on their coordinates whether it covers all markers or
        # half of them; summing only the usable markers would halve the score.
        markers = self._install_synthetic_panel(marker_count=20)
        full_vcf = self._write_indexed_vcf("sample_all_markers.vcf", markers, usable_count=20)
        full = call_operation("ancestry.project_pca", {"agi_path": str(default_agi_path(full_vcf))})
        half_vcf = self._write_indexed_vcf("sample_half_markers.vcf", markers, usable_count=10)
        half = call_operation("ancestry.project_pca", {"agi_path": str(default_agi_path(half_vcf))})

        reference_pc1 = next(
            row["scores"][0]
            for row in reference_panels.load_panel()["reference_scores"]
            if row["sample_id"] == "EUR1"
        )
        self.assertEqual(half["sample_qc"]["usable_marker_count"], 10)
        self.assertEqual(half["pca_projection"]["used_marker_count"], 10)
        self.assertEqual(half["pca_projection"]["missing_marker_count"], 10)
        self.assertAlmostEqual(full["pca_projection"]["component_scores"]["PC1"], reference_pc1, places=6)
        self.assertAlmostEqual(half["pca_projection"]["component_scores"]["PC1"], reference_pc1, places=6)
        self.assertIn("EUR", [group["label"] for group in half["nearest_reference_groups"][:2]])

    def _lift_first_markers(self, count: int) -> None:
        self.addCleanup(get_liftover.cache_clear)
        path = chain_file_path("38", "37")
        path.parent.mkdir(parents=True, exist_ok=True)
        length = 1000 * count
        path.write_bytes(gzip.compress(
            f"chain 10 chr1 30000 + 0 {length} chr1 30000 + 0 {length} 1\n{length}\n\n".encode()
        ))
        built = panel_build.build_grch37_panel_from_grch38()
        self.assertEqual(built["marker_count"], count)

    def test_all_retained_markers_still_require_independent_components(self) -> None:
        markers = self._install_synthetic_panel(marker_count=24)
        self._lift_first_markers(1)
        self._write_indexed_vcf("lifted.vcf", markers, usable_count=1, genome_build="GRCh37")
        for operation in ("ancestry.project_pca", "ancestry.estimate_population_context"):
            result = call_operation(operation, {})
            self.assertEqual(result["status"], "insufficient_component_rank")
            self.assertIsNone(result["pca_projection"])
            self.assertEqual(result["nearest_reference_groups"], [])
            self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
        qc = call_operation("ancestry.check_sample_overlap", {})["sample_qc"]
        self.assertEqual(qc["projection_rank"], 1)
        self.assertEqual(qc["marker_overlap_quality"], "insufficient")
        self.assertFalse(qc["projection_allowed"])
        self.assertAlmostEqual(qc["overlap_fraction"], 1 / 24)

    def test_two_independent_rows_cannot_restore_overlap_lost_in_liftover(self) -> None:
        markers = self._install_synthetic_panel(marker_count=24)
        self._lift_first_markers(2)
        self._write_indexed_vcf("lifted.vcf", markers, usable_count=2, genome_build="GRCh37")
        result = call_operation("ancestry.project_pca", {})
        self.assertEqual(result["status"], "insufficient_overlap")
        self.assertAlmostEqual(result["sample_qc"]["overlap_fraction"], 2 / 24)
        self.assertIsNone(result["pca_projection"])

    def test_complete_sample_cannot_project_onto_collinear_loadings(self) -> None:
        markers = self._install_synthetic_panel(marker_count=8)
        self._write_indexed_vcf("complete.vcf", markers, usable_count=8)
        reference_panels.panel_paths()["pca_loadings"].write_text(
            "marker_id\tPC1\tPC2\n" + "".join(f"m{i}\t1\t-1\n" for i in range(8)), encoding="utf-8"
        )
        result = call_operation("ancestry.project_pca", {})
        self.assertEqual(result["status"], "insufficient_component_rank")
        self.assertEqual(result["sample_qc"]["projection_rank"], 1)
        self.assertIsNone(result["pca_projection"])

    def test_panel_inventory_reports_broken_tables_until_repaired(self) -> None:
        for build in ancestry_policy.SUPPORTED_BUILDS:
            self._install_synthetic_panel(marker_count=8, genome_build=build)
            paths = reference_panels.panel_paths(build)
            for name, content in (("samples", "incomplete"), ("manifest", "[]"), ("panel_stats", "{")):
                with self.subTest(build=build, file=name):
                    original = paths[name].read_text()
                    try:
                        paths[name].write_text(content)
                        inventory = call_operation("ancestry.list_reference_panels")
                        panel = next(p for p in inventory["panels"] if p["genome_build"] == build)
                        self.assertEqual((panel["status"], panel["installed"], panel["marker_count"]),
                                         ("invalid_install", False, None))
                    finally:
                        paths[name].write_text(original)
        inventory = call_operation("ancestry.list_reference_panels")
        self.assertEqual(inventory["summary"]["installed_count"], len(ancestry_policy.SUPPORTED_BUILDS))

    def test_panel_counts_keys_and_component_labels_must_agree(self) -> None:
        markers = self._install_synthetic_panel(marker_count=8)
        self._write_indexed_vcf("sample.vcf", markers, usable_count=8)
        paths = reference_panels.panel_paths()
        for index, (table, change) in enumerate((
            ("manifest", lambda text: json.dumps({**json.loads(text), "sample_count": 3})),
            ("panel_stats", lambda text: json.dumps({**json.loads(text), "marker_count": 7})),
            ("manifest", lambda text: json.dumps({**json.loads(text), "component_count": 1})),
            ("markers", lambda text: "\n".join(text.splitlines()[:3])),
            ("markers", lambda text: text.replace("m0\t1\t", "m0\tX\t")),
            ("markers", lambda text: text.replace("\tref\t", "\twrong\t")),
            ("markers", lambda text: text.replace("m1\t1\t2000", "m1\tchr1\t1000")),
            ("pca_loadings", lambda text: text + "unknown\t1\t2\n"),
            ("pca_loadings", lambda text: "\n".join(row.rsplit("\t", 1)[0] for row in text.splitlines())),
            ("pca_loadings", lambda text: text.replace("PC2", "PC3")),
            ("pca_loadings", lambda text: text.replace("PC2", "PC1")),
            ("samples", lambda text: text.replace("EUR1", "EUR2")),
            ("reference_scores", lambda text: text.replace("EUR1", "OTHER")),
            ("reference_scores", lambda text: text.replace("EUR1", "EUR2")),
            ("reference_scores", lambda text: text.replace("PC2", "PC3")),
            ("reference_scores", lambda text: text.replace("EUR1\tCEU", "EUR1\tOTHER")),
        )):
            with self.subTest(table=table, case=index):
                original = paths[table].read_text()
                try:
                    paths[table].write_text(change(original))
                    result = call_operation("ancestry.project_pca", {})
                    self.assertEqual(result["status"], "invalid_reference_panel")
                    self.assertIsNone(result["pca_projection"])
                    self.assertFalse(result["sample_qc"]["projection_allowed"])
                    self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
                    self.assertIn("--force", result["next_actions"][0]["install_command"])
                finally:
                    paths[table].write_text(original)
        self.assertEqual(call_operation("ancestry.project_pca", {})["status"], "completed")

    def test_lifted_panel_keeps_the_original_score_scale_and_overlap_denominator(self) -> None:
        markers = self._install_synthetic_panel(marker_count=24)
        self._lift_first_markers(12)
        for usable in (12, 10):
            with self.subTest(usable=usable):
                self._write_indexed_vcf(f"source{usable}.vcf", markers, usable_count=usable)
                source = call_operation("ancestry.project_pca", {})
                self._write_indexed_vcf(f"lifted{usable}.vcf", markers, usable_count=usable, genome_build="GRCh37")
                lifted = call_operation("ancestry.project_pca", {})
                self.assertEqual(lifted["status"], "completed")
                for component, score in source["pca_projection"]["component_scores"].items():
                    self.assertAlmostEqual(lifted["pca_projection"]["component_scores"][component], score)
                qc = lifted["sample_qc"]
                self.assertAlmostEqual(qc["overlap_fraction"], usable / 24)
                self.assertEqual(qc["panel_marker_count"], 24)
                self.assertEqual(qc["missing_marker_count"], 24 - usable)
                self.assertEqual(qc["missing_marker_reasons"]["liftover_dropped"], 12)
                self.assertEqual(qc["marker_overlap_quality"], source["sample_qc"]["marker_overlap_quality"])

    def test_lifted_panel_without_original_scale_requires_a_local_rebuild(self) -> None:
        markers = self._install_synthetic_panel(marker_count=24)
        self._lift_first_markers(12)
        self._write_indexed_vcf("lifted.vcf", markers, usable_count=12, genome_build="GRCh37")
        stats = reference_panels.panel_paths("GRCh37")["panel_stats"]
        original = json.loads(stats.read_text())
        original.pop("dropped_loading_gram", None)
        for fields in (
            {},
            {"dropped_loading_gram": [[1.0]]},
            {"dropped_loading_gram": [[-10.0, 120.0], [0.0, 0.0]]},
            {"dropped_loading_gram": [[1.0, 0.1], [0.2, 1.0]]},
            {"dropped_loading_gram": [[1.0, 2.0], [2.0, 1.0]]},
        ):
            with self.subTest(fields=fields):
                stats.write_text(json.dumps({**original, **fields}))
                blocked = call_operation("ancestry.project_pca", {})
                self.assertEqual(blocked["status"], "reference_scale_unavailable")
                self.assertIsNone(blocked["pca_projection"])
                self.assertEqual(blocked["next_actions"][0]["library"], "ancestry-1000g-30x-grch37")
                self.assertEqual(panel_build.build_grch37_panel_from_grch38()["status"], "completed")
        self.assertEqual(panel_build.build_grch37_panel_from_grch38()["status"], "cached")
        self.assertEqual(call_operation("ancestry.project_pca", {})["status"], "completed")

    def test_partial_lift_accepts_roundoff_at_a_zero_eigenvalue(self) -> None:
        markers = self._install_synthetic_panel(marker_count=24)
        self._lift_first_markers(23)
        self._write_indexed_vcf("lifted.vcf", markers, usable_count=23, genome_build="GRCh37")
        original = call_operation("ancestry.project_pca", {})["pca_projection"]["component_scores"]
        stats = reference_panels.panel_paths("GRCh37")["panel_stats"]
        values = json.loads(stats.read_text())
        gram = values["dropped_loading_gram"]
        gram[0][1] *= 1 + 2e-16
        gram[1][1] *= 1 - 2e-16
        stats.write_text(json.dumps(values))
        self.assertEqual(panel_build.build_grch37_panel_from_grch38()["status"], "cached")
        result = call_operation("ancestry.project_pca", {})["pca_projection"]["component_scores"]
        for name, value in result.items():
            self.assertAlmostEqual(value, original[name])

    def test_overlap_action_projects_the_requested_profile_with_the_same_policy(self) -> None:
        markers = self._install_synthetic_panel(marker_count=20)
        self._write_indexed_vcf("partial.vcf", markers, usable_count=13)
        target = runtime_context.active_agi_record()
        self._write_indexed_vcf("complete.vcf", markers, usable_count=20)
        current = runtime_context.active_agi_record()
        settings = {"min_ancestry_overlap": 0.625, "moderate_ancestry_overlap": 0.7,
                    "high_ancestry_overlap": 0.9}
        request = dict(settings, agi_path=target["agi_path"], genome_build="hg38")
        overlap = call_operation("ancestry.check_sample_overlap", request)
        self.assertEqual(overlap["sample_qc"]["marker_overlap_quality"], "low")
        action, = overlap["next_actions"]
        self.assertEqual([action], overlap["evidence_envelope"]["next_actions"])
        self.assertEqual(action["operation"], "ancestry.project_pca")
        self.assertEqual(action["params"], dict(settings, agi_id=target["agi_id"], genome_build="GRCh38"))
        projection = call_operation("genomi.invoke", {"tool": action["operation"], "params": action["params"]})
        self.assertEqual(projection["sample_qc"], overlap["sample_qc"])
        self.assertEqual(projection["pca_projection"]["used_marker_count"], 13)
        self.assertEqual(call_operation(action["operation"])["pca_projection"]["used_marker_count"], 20)
        estimate = call_operation("ancestry.estimate_population_context", action["params"])
        self.assertEqual(estimate["pca_projection"], projection["pca_projection"])
        self.assertEqual(runtime_context.active_agi_record()["agi_id"], current["agi_id"])
        with self.assertRaises(OperationError) as mixed:
            call_operation(action["operation"], dict(action["params"], agi_path=current["agi_path"]))
        self.assertEqual(mixed.exception.code, "invalid_params")
        runtime_context.revoke_agi_access(agi_id=target["agi_id"])
        with self.assertRaises(OperationError) as refused:
            call_operation(action["operation"], action["params"])
        self.assertEqual(refused.exception.code, "active_genome_index_approval_required")

    def test_projection_floor_and_quality_grades_are_independent_and_scoped(self) -> None:
        markers = self._install_synthetic_panel(marker_count=20)
        self._write_indexed_vcf("sample_floor.vcf", markers, usable_count=10)
        for op in ("ancestry.check_sample_overlap", "ancestry.project_pca", "ancestry.estimate_population_context"):
            with self.subTest(op=op):
                blocked = call_operation("genomi.invoke", {"tool": op, "params": {"min_ancestry_overlap": 0.501}})
                self.assertEqual(blocked["status"], "insufficient_overlap")
                self.assertFalse(blocked["sample_qc"]["projection_allowed"])
                self.assertIsNone(blocked.get("pca_projection"))
                self.assertEqual(blocked["sample_qc"]["thresholds"]["min_ancestry_overlap"], 0.501)
                self.assertEqual(blocked["sample_qc"]["marker_overlap_quality"], "insufficient")
                low = call_operation(op, {"min_ancestry_overlap": 0.5, "moderate_ancestry_overlap": 0.6})
                self.assertEqual(low["status"], "completed")
                self.assertEqual(low["sample_qc"]["marker_overlap_quality"], "low")
                self.assertTrue(low["sample_qc"]["projection_allowed"])
                high = call_operation(op, {"moderate_ancestry_overlap": 0.45, "high_ancestry_overlap": 0.5})
                self.assertEqual(high["sample_qc"]["marker_overlap_quality"], "high")
                default = call_operation(op)
                qc = default["sample_qc"]
                self.assertEqual(qc["marker_overlap_quality"], "moderate")
                self.assertEqual(qc["overlap_fraction"], 0.5)
                defaults = {d["parameter"]: d["value"] for d in default["defaults_applied"]}
                for key, value in [
                    ("min_ancestry_overlap", 0.2),
                    ("moderate_ancestry_overlap", 0.5),
                    ("high_ancestry_overlap", 0.8),
                ]:
                    self.assertEqual(qc["thresholds"][key], value)
                    self.assertEqual(defaults[key], value)
                if "pca_projection" in default:
                    self.assertEqual(default["pca_projection"]["component_scores"], low["pca_projection"]["component_scores"])

    def test_thresholds_reject_invalid_policy_and_preserve_rank_requirement(self) -> None:
        markers = self._install_synthetic_panel(marker_count=5)
        self._write_indexed_vcf("sample_rank.vcf", markers, usable_count=1)
        for invalid in [
            {"min_ancestry_overlap": 0.19},
            {"high_ancestry_overlap": 1.1},
            {"moderate_ancestry_overlap": 0.8},
            {"moderate_ancestry_overlap": 0.75, "high_ancestry_overlap": 0.7},
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(OperationError) as caught:
                call_operation("ancestry.project_pca", invalid)
            self.assertEqual(caught.exception.code, "invalid_params")
        result = call_operation("ancestry.project_pca", {"min_ancestry_overlap": 0.2})
        self.assertEqual(result["status"], "insufficient_component_rank")
        self.assertFalse(result["sample_qc"]["projection_allowed"])
        self.assertIsNone(result["pca_projection"])

    def test_overlap_thresholds_block_low_overlap_projection(self) -> None:
        markers = self._install_synthetic_panel(marker_count=8)
        vcf = self._write_indexed_vcf("sample_low.vcf", markers, usable_count=1)

        with self._tiny_thresholds():
            result = call_operation("ancestry.project_pca", {"agi_path": str(default_agi_path(vcf))})

        self.assertEqual(result["status"], "insufficient_overlap")
        self.assertFalse(result["sample_qc"]["projection_allowed"])
        self.assertIsNone(result["pca_projection"])
        self.assertEqual(result["sample_qc"]["usable_marker_count"], 1)
        self.assertEqual(result["sample_qc"]["missing_marker_count"], 7)
        self.assertEqual(result["sample_qc"]["marker_overlap_quality"], "insufficient")

    def test_overlap_uses_bulk_agi_dosage_reader(self) -> None:
        markers = self._install_synthetic_panel(marker_count=20)
        vcf = self._write_indexed_vcf("sample_bulk.vcf", markers, usable_count=20)

        with self._tiny_thresholds(), mock.patch.object(
            ActiveGenomeIndexReader,
            "query_region",
            side_effect=AssertionError("ancestry overlap must not query one marker at a time"),
        ):
            result = call_operation("ancestry.check_sample_overlap", {"agi_path": str(default_agi_path(vcf))})

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["sample_qc"]["usable_marker_count"], 20)
        self.assertEqual(result["sample_qc"]["missing_marker_count"], 0)
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "evidence_present")
        self.assertTrue(envelope["personal_context"]["uses_personal_dna"])
        self.assertEqual(envelope["coverage"]["consulted_sources"], ["active_genome_index", "ancestry-1000g-30x-grch38"])
        self.assertEqual(envelope["observations"]["usable_marker_count"], 20)

    def test_reference_block_span_uses_panel_marker_reference_allele(self) -> None:
        markers = [
            {"marker_id": "m0", "chrom": "1", "pos": 1000, "ref": "A", "alt": "C"},
            {"marker_id": "m1", "chrom": "1", "pos": 2000, "ref": "G", "alt": "C"},
        ]
        samples = [
            {"sample_id": "EUR1", "population": "CEU", "superpopulation": "EUR", "sex": ""},
            {"sample_id": "EUR2", "population": "CEU", "superpopulation": "EUR", "sex": ""},
            {"sample_id": "AFR1", "population": "YRI", "superpopulation": "AFR", "sex": ""},
            {"sample_id": "AFR2", "population": "YRI", "superpopulation": "AFR", "sex": ""},
        ]
        write_synthetic_panel(
            reference_panels.panel_dir(),
            samples=samples,
            markers=markers,
            genotype_rows=[[0.0, 0.0, 2.0, 2.0] for _ in markers],
            component_count=2,
        )
        vcf = self._write_reference_block_vcf("sample_reference_span.vcf")

        result = call_operation("ancestry.check_sample_overlap", {"agi_path": str(default_agi_path(vcf))})

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["sample_qc"]["usable_marker_count"], 2)
        self.assertEqual(result["sample_qc"]["missing_marker_count"], 0)

    def test_grch37_sample_without_grch37_panel_prompts_install(self) -> None:
        # Only the GRCh38 synthetic panel is installed. A GRCh37 sample must
        # surface the GRCh37-panel install prompt rather than crashing or
        # silently using the wrong panel.
        markers = self._install_synthetic_panel(marker_count=8)
        vcf = self._write_indexed_vcf("sample_grch37.vcf", markers, usable_count=8)
        runtime_context.set_active_agi_from_source(
            vcf,
            status="parsed",
            agi_path=default_agi_path(vcf),
            genome_build="GRCh37",
        )
        runtime_context.approve_agi_access(reason="test approved Active Genome Index access")

        with self._tiny_thresholds():
            result = call_operation("ancestry.check_sample_overlap")

        self.assertEqual(result["status"], "requires_library_install")
        self.assertEqual(result["missing_library"]["library"], "ancestry-1000g-30x-grch37")
        # The install command includes the prereqs (GRCh38 panel + liftover-chains)
        # alongside the GRCh37 panel so one shell invocation produces everything
        # needed for the local lift.
        install_command = result["missing_library"]["install_command"]
        self.assertIn("ancestry-1000g-30x-grch37", install_command)
        self.assertIn("liftover-chains", install_command)
        defaults = {item["parameter"]: item for item in result["defaults_applied"]}
        self.assertEqual(defaults["genome_build"]["value"], "GRCh37")
        self.assertEqual(result["reference_panel"]["panel_id"], "1000g_30x_grch37")
        self.assertEqual(result["reference_panel"]["genome_build"], "GRCh37")

    def test_grch37_sample_with_grch37_panel_runs_overlap(self) -> None:
        # Install a synthetic GRCh37 panel and verify the GRCh37 sample is
        # actually projected against it, with the envelope and sample_qc
        # pointing at the GRCh37 panel id.
        markers = self._install_synthetic_panel(marker_count=8, genome_build="GRCh37")
        vcf = self._write_indexed_vcf("sample_grch37.vcf", markers, usable_count=8)
        runtime_context.set_active_agi_from_source(
            vcf,
            status="parsed",
            agi_path=default_agi_path(vcf),
            genome_build="GRCh37",
        )
        runtime_context.approve_agi_access(reason="test approved Active Genome Index access")

        with self._tiny_thresholds():
            result = call_operation("ancestry.check_sample_overlap")

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["sample_qc"]["genome_build"], "GRCh37")
        self.assertEqual(result["sample_qc"]["usable_marker_count"], 8)
        self.assertEqual(result["sample_qc"]["marker_overlap_quality"], "high")
        self.assertEqual(result["reference_panel"]["panel_id"], "1000g_30x_grch37")
        self.assertEqual(result["reference_panel"]["genome_build"], "GRCh37")
        self.assertEqual(result["reference_panel"]["library"], "ancestry-1000g-30x-grch37")
        self.assertEqual(result["evidence_envelope"]["coverage"]["libraries"][0]["library"], "ancestry-1000g-30x-grch37")

    def test_ancestry_build_aliases_use_matching_panel_policy(self) -> None:
        markers = self._install_synthetic_panel(marker_count=8, genome_build="GRCh37")
        vcf = self._write_indexed_vcf("sample_b37_alias.vcf", markers, usable_count=8)
        runtime_context.set_active_agi_from_source(
            vcf,
            status="parsed",
            agi_path=default_agi_path(vcf),
            genome_build="b37",
        )
        runtime_context.approve_agi_access(reason="test approved Active Genome Index access")

        with self._tiny_thresholds():
            result = call_operation("ancestry.check_sample_overlap")

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["sample_qc"]["genome_build"], "GRCh37")
        self.assertEqual(result["reference_panel"]["library"], "ancestry-1000g-30x-grch37")

    def test_explicit_build_conflict_with_agi_build_is_rejected(self) -> None:
        markers = self._install_synthetic_panel(marker_count=1)
        vcf = self._write_indexed_vcf("sample_build_conflict.vcf", markers, usable_count=1)
        runtime_context.set_active_agi_from_source(
            vcf,
            status="parsed",
            agi_path=default_agi_path(vcf),
            genome_build="GRCh37",
        )
        runtime_context.approve_agi_access(reason="test approved Active Genome Index access")

        result = call_operation(
            "ancestry.check_sample_overlap",
            {"agi_path": str(default_agi_path(vcf)), "genome_build": "GRCh38"},
        )

        self.assertEqual(result["status"], "out_of_scope_for_input")
        self.assertEqual(result["requested_genome_build"], "GRCh38")
        self.assertEqual(result["active_genome_index_genome_build"], "GRCh37")
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
        self.assertEqual(
            result["evidence_envelope"]["guidance"],
            ["out_of_scope_for_input:use_active_genome_index_genome_build"],
        )

    def test_consumer_array_no_call_reason_is_preserved_in_overlap_qc(self) -> None:
        markers = self._install_synthetic_panel(marker_count=2, genome_build="GRCh37")
        raw = Path(self._home_tmp.name) / "genome_Array_No_Call_v5_Full_20260101010101.txt"
        raw.write_text(
            "# This data file generated by 23andMe at: Thu Jan 01 01:01:01 2026\n"
            "# We are using reference human assembly build 37 (also known as Annotation Release 104).\n"
            "# rsid\tchromosome\tposition\tgenotype\n"
            f"rsNoCall\t{markers[0]['chrom']}\t{markers[0]['pos']}\t--\n"
            f"rsCalled\t{markers[1]['chrom']}\t{markers[1]['pos']}\tCC\n",
            encoding="utf-8",
        )
        parsed = call_operation("genomi.parse_source", {"source": str(raw)})
        runtime_context.approve_agi_access(source=str(raw), reason="test approved Active Genome Index access")

        with self._tiny_thresholds():
            result = call_operation(
                "ancestry.check_sample_overlap",
                {
                    "agi_path": parsed["outputs"]["agi_path"],
                    "genome_build": "b37",
                },
            )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["sample_qc"]["usable_marker_count"], 1)
        self.assertEqual(result["sample_qc"]["missing_marker_count"], 1)
        self.assertEqual(result["sample_qc"]["missing_marker_reasons"], {"missing_genotype": 1})
        self.assertEqual(result["evidence_envelope"]["observations"]["usable_marker_count"], 1)
        self.assertEqual(
            result["sample_qc"]["missing_marker_examples"][0],
            {"marker_id": "m0", "reason": "missing_genotype", "detail": [{"reason": "missing_genotype", "basis": "consumer_array"}]},
        )

    def test_unsupported_ancestry_build_is_out_of_scope(self) -> None:
        markers = self._install_synthetic_panel(marker_count=8)
        vcf = self._write_indexed_vcf("sample_unsupported_build.vcf", markers, usable_count=8)

        result = call_operation(
            "ancestry.check_sample_overlap",
            {"agi_path": str(default_agi_path(vcf)), "genome_build": "CHM13"},
        )

        self.assertEqual(result["status"], "out_of_scope_for_input")
        self.assertEqual(result["supported_genome_builds"], list(ancestry_policy.SUPPORTED_BUILDS))
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertEqual(envelope["observations"]["genome_build"], "CHM13")
        self.assertEqual(envelope["observations"]["supported_genome_builds"], list(ancestry_policy.SUPPORTED_BUILDS))

    def _install_synthetic_panel(
        self, *, marker_count: int, genome_build: str = "GRCh38"
    ) -> list[dict[str, object]]:
        samples = [
            {"sample_id": "EUR1", "population": "CEU", "superpopulation": "EUR", "sex": ""},
            {"sample_id": "EUR2", "population": "CEU", "superpopulation": "EUR", "sex": ""},
            {"sample_id": "AFR1", "population": "YRI", "superpopulation": "AFR", "sex": ""},
            {"sample_id": "AFR2", "population": "YRI", "superpopulation": "AFR", "sex": ""},
        ]
        markers = [
            {"marker_id": f"m{index}", "chrom": "1", "pos": 1000 + index * 1000, "ref": "A", "alt": "C"}
            for index in range(marker_count)
        ]
        genotype_rows = [[2.0, 2.0, 0.0, 0.0] for _ in markers]
        write_synthetic_panel(
            reference_panels.panel_dir(genome_build=genome_build),
            samples=samples,
            markers=markers,
            genotype_rows=genotype_rows,
            component_count=2,
            genome_build=genome_build,
            panel_id=ancestry_source_context.panel_id_for_build(genome_build),
            panel_library=ancestry_source_context.panel_library_for_build(genome_build),
        )
        return markers

    def _write_indexed_vcf(
        self, name: str, markers: list[dict[str, object]], *, usable_count: int, genome_build: str = "GRCh38"
    ) -> Path:
        vcf = Path(self._home_tmp.name) / name
        lines = [
            "##fileformat=VCFv4.2",
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">',
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE",
        ]
        for marker in markers[:usable_count]:
            lines.append(
                "\t".join(
                    [
                        str(marker["chrom"]),
                        str(marker["pos"]),
                        str(marker["marker_id"]),
                        str(marker["ref"]),
                        str(marker["alt"]),
                        ".",
                        "PASS",
                        ".",
                        "GT",
                        "1/1",
                    ]
                )
            )
        vcf.write_text("\n".join(lines) + "\n", encoding="utf-8")
        create_active_genome_index(vcf, parallel_workers=1, reuse_existing=False)
        runtime_context.set_active_agi_from_source(
            vcf,
            status="parsed",
            agi_path=default_agi_path(vcf),
            genome_build=genome_build,
        )
        runtime_context.approve_agi_access(reason="test approved Active Genome Index access")
        return vcf

    def _write_reference_block_vcf(self, name: str) -> Path:
        vcf = Path(self._home_tmp.name) / name
        vcf.write_text(
            "\n".join(
                [
                    "##fileformat=VCFv4.2",
                    '##INFO=<ID=END,Number=1,Type=Integer,Description="End position">',
                    '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">',
                    "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE",
                    "1\t1000\t.\tA\t.\t.\tPASS\tEND=2000\tGT\t0/0",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        create_active_genome_index(vcf, parallel_workers=1, reuse_existing=False)
        runtime_context.set_active_agi_from_source(
            vcf,
            status="parsed",
            agi_path=default_agi_path(vcf),
            genome_build="GRCh38",
        )
        runtime_context.approve_agi_access(reason="test approved Active Genome Index access")
        return vcf

    def _tiny_thresholds(self):
        # Fraction-of-panel grading is panel-size-agnostic, so no patching is
        # needed for the 8-marker synthetic panel. Kept as a no-op context
        # manager to preserve the existing call sites in this file.
        from contextlib import nullcontext
        return nullcontext()


if __name__ == "__main__":
    unittest.main()
