"""Public panel imports and private continuations through the MCP boundary."""

import gzip
import json
import shlex
from pathlib import Path
from unittest.mock import patch

from genomi.capabilities.prs import harmonize, scorer
from genomi.operations import call_operation
from genomi.operations.registry import handlers_ancestry_prs
from genomi.runtime import context
from genomi.runtime.liftover import chain_file_path, get_liftover
from genomi.runtime.libraries import manager, reference_genotypes, tabix_range
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase
from tests.support.capabilities.prs_reference import PGS_ID, ReferenceWorld
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

IMPORT = "prs.import_reference_genotypes"
CALCULATE = "prs.calculate_score"
SITE_ROWS = (
    "1\t100\tC\tA\t2",
    "1\t400\tT\tC\t1",
    "2\t70000\tT\tA\t0.4",
    "2\t900\tA\tG\t0.3",
    "2\t60000\tC\tT\t0.8",  # absent from the personal genome and panel
)
SETTINGS = {
    "min_score_variants": 3, "min_score_overlap": 0.4,
    "moderate_score_overlap": 0.7, "high_score_overlap": 0.85,
    "skip_ambiguous_palindromic": False, "min_compared_variants": 3,
    "min_reference_samples": 50, "min_reference_group_samples": 21,
    "reference_samples_per_component": 25,
    "min_ancestry_overlap": 0.3, "moderate_ancestry_overlap": 0.6, "high_ancestry_overlap": 0.9,
}
IDENTITY = "chain 10 chr1 1000 + 0 1000 chr1 1000 + 0 1000 1\n1000\n\n"


class ReferenceSelectionTests(McpTrajectoryMixin, PolygenicScoreTestBase):
    def setUp(self):
        super().setUp()
        self.root = Path(self._home_tmp.name)
        self.world = ReferenceWorld(self.root / "panel")
        self.source = self.enterContext(self.world.use_local_reference_panel())

    def _import(self, rows=SITE_ROWS, *, score_id=PGS_ID, move=False, build="GRCh38"):
        path = self.root / "weights.txt"
        path.write_text(
            "chr_name\tchr_position\teffect_allele\tother_allele\teffect_weight\n"
            + "\n".join(rows) + "\n"
        )
        params = {"scoring_file": str(path), "genome_build": build}
        if score_id:
            params["pgs_id"] = score_id
        result = call_operation("prs.import_scoring_file", params)
        self.assertEqual(result["status"], "completed")
        folder = Path(result["score_cache"]["score_dir"])
        return str(folder.rename(self.root / "caller-copy") if move else folder)

    def _action(self, result, operation):
        self.assertEqual(result["next_actions"], result["evidence_envelope"]["next_actions"])
        action, = (row for row in result["next_actions"] if row.get("operation") == operation)
        return action

    def _public_import(self, **params):
        with patch.object(handlers_ancestry_prs, "open_agi", side_effect=AssertionError("public import read a genome")):
            return self.tool(IMPORT, **params)

    def test_distinct_sites_resume_the_right_panel_and_return_to_the_approved_calculation(self):
        folder = self._import(move=True)
        self._import([
            "1\t200\tG\tT\t-3", "1\t300\tG\tA\t1", "1\t20000\tA\tG\t0.75",
            "1\t50000\tC\tT\t1", "2\t500\tG\tC\t-1",
        ])
        default = self._public_import(pgs_id=PGS_ID)
        self.assertEqual(default["reference_genotypes"]["found_variant_count"], 5)
        self.world.install_ancestry_panel()
        self._select_approved_agi(self.world.write_person_vcf("first.vcf"))
        approved = context.active_agi_record()
        score = self.tool(CALCULATE, score_dir=folder, pgs_id=PGS_ID, **SETTINGS)
        self.assertAlmostEqual(score["score_result"]["raw_weighted_score"], 4.7)
        self.assertEqual(score["score_result"]["reference_distribution"]["status"], "requires_reference_genotypes")
        self.assertTrue(score["ask_user"]["question"])
        for item in (
            score["ask_user"], score["score_result"]["reference_distribution"]["missing_library"],
            *score["next_actions"], *score["evidence_envelope"]["coverage"]["libraries"],
        ):
            self.assertFalse(item.get("install_command"))
        self.assertFalse(folder in json.dumps(score))
        fetch = self._action(score, IMPORT)
        self.assertEqual(fetch["params"], {"genome_build": "GRCh38"})
        self.assertEqual(fetch["required_params"], ["score_dir"])
        repeat = self._action(score, CALCULATE)
        self.assertEqual(repeat["params"], {"agi_id": approved["agi_id"], "genome_build": "GRCh38", **SETTINGS})
        self.assertEqual(repeat["required_params"], ["score_dir"])
        self.assertEqual(self.tool(CALCULATE, **repeat["params"])["status"], "requires_score_import")

        self._select_approved_agi(self._write_indexed_vcf("other.vcf", include_positions={400}))
        current = context.active_agi_record()
        self.source.reset_mock()
        withheld = self._public_import(error=True, **fetch["params"])
        self.assertEqual(withheld["error"], "invalid_params")
        self.source.assert_not_called()
        read = tabix_range.read_window_lines

        def interrupt(source, span, **kwargs):
            if span.contig == "chr2":
                raise TimeoutError("synthetic interruption")
            return read(source, span, **kwargs)

        with (
            patch.object(reference_genotypes, "FETCH_ATTEMPTS", 1),
            patch.object(tabix_range, "read_window_lines", side_effect=interrupt),
            patch.object(manager, "materialize_prs_reference_genotypes", wraps=manager.materialize_prs_reference_genotypes) as store,
        ):
            interrupted = self._public_import(score_dir=folder, **fetch["params"])
        self.assertEqual(interrupted["status"], "source_unavailable")
        self.assertEqual(interrupted["progress"], {"requested_variant_count": 5, "stored_variant_count": 2})
        self.assertEqual([(v.chrom, v.pos) for v in store.call_args.kwargs["requests"]],
                         [("1", 100), ("1", 400), ("2", 70000), ("2", 900), ("2", 60000)])
        retry, = interrupted["next_actions"]
        self.assertEqual(retry["operation"], IMPORT)
        self.assertEqual(retry["params"], fetch["params"])
        self.assertEqual(retry["required_params"], ["score_dir"])
        self.assertFalse(folder in json.dumps(interrupted))
        self.assertEqual(self._public_import(error=True, **retry["params"])["error"], "invalid_params")
        self.source.reset_mock()
        resumed = self._public_import(score_dir=folder, **retry["params"])
        self.source.assert_called_once_with("2")
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["next_actions"], [{"action": "repeat_original_score_calculation"}])
        self.assertEqual(resumed["reference_genotypes"]["not_in_panel_variant_count"], 2)
        self.assertFalse(approved["agi_id"] in json.dumps(resumed))

        self.source.reset_mock()
        cached = self._public_import(score_dir=folder)
        self.assertEqual(cached["status"], "already_installed")
        self.assertEqual(cached["reference_genotypes"], resumed["reference_genotypes"])
        self.assertEqual(cached["next_actions"], resumed["next_actions"])
        self.assertEqual(self._public_import(pgs_id=PGS_ID)["reference_genotypes"], default["reference_genotypes"])
        self.source.assert_not_called()
        result = self.tool(CALCULATE, score_dir=folder, **repeat["params"])
        self.assertEqual(result["sample_qc"], score["sample_qc"])
        comparison = result["score_result"]["reference_distribution"]
        self.assertEqual(comparison["status"], "completed")
        self.assertEqual(comparison["reference_panel"], resumed["reference_genotypes"])
        self.assertEqual(comparison["compared_variants"]["count"], 3)
        self.assertAlmostEqual(comparison["compared_variants"]["person_score"], 4.4)
        self.assertEqual(context.active_agi_record()["agi_id"], current["agi_id"])
        context.revoke_agi_access(agi_id=approved["agi_id"])
        refused = self.tool(CALCULATE, score_dir=folder, error=True, **repeat["params"])
        self.assertEqual(refused["error"], "active_genome_index_approval_required")

    def test_installed_score_reuses_panel_from_reweighted_copy(self):
        self._check_weight_reuse(copy_first=True)

    def test_reweighted_copy_reuses_installed_panel(self):
        self._check_weight_reuse(copy_first=False)

    def _check_weight_reuse(self, *, copy_first):
        folder = self._import(move=True)
        self._import(["1\t100\tC\tA\t-3", *SITE_ROWS[1:]])
        self.world.install_ancestry_panel()
        self._select_approved_agi(self.world.write_person_vcf("sample.vcf"))
        first = self._public_import(**({"score_dir": folder} if copy_first else {"pgs_id": PGS_ID}))
        self.source.reset_mock()
        self.assertEqual(self._public_import(pgs_id=PGS_ID)["status"], "already_installed")
        self.assertEqual(self._public_import(score_dir=folder)["status"], "already_installed")
        self.source.assert_not_called()
        copy = self.tool(CALCULATE, score_dir=folder, **SETTINGS)
        installed = self.tool(CALCULATE, pgs_id=PGS_ID, **SETTINGS)
        for result, raw in ((copy, 4.7), (installed, -5.3)):
            self.assertAlmostEqual(result["score_result"]["raw_weighted_score"], raw)
            reference = result["score_result"]["reference_distribution"]
            self.assertEqual(reference["status"], "completed")
            self.assertEqual(reference["reference_panel"], first["reference_genotypes"])
            self.assertAlmostEqual(reference["compared_variants"]["person_score"], raw - 0.3)

    def test_cross_build_custom_score_uses_public_coordinates_and_personal_sample_build(self):
        folder = self._import(score_id=None)
        self.world.install_ancestry_panel(genome_build="GRCh37")
        self._select_approved_agi(self.world.write_person_vcf("sample.vcf"), genome_build="GRCh37")
        with (
            patch.object(scorer, "liftover_preflight", return_value={"status": "available"}),
            patch.object(harmonize, "get_liftover") as lifter,
        ):
            lifter.return_value.lift_position_full.side_effect = lambda chrom, pos: (chrom, pos, "+")
            score = self.tool(CALCULATE, score_dir=folder, **SETTINGS)
            score_id = score["polygenic_score"]["pgs_id"]
            self.assertTrue(score_id.startswith("CUSTOM-"))
            self.assertEqual({a["operation"] for a in score["next_actions"]}, {IMPORT, CALCULATE, "prs.check_score_overlap"})
            fetch = self._action(score, IMPORT)
            self.assertEqual(fetch["params"], {"pgs_id": score_id, "genome_build": "GRCh38"})
            self.assertEqual(json.loads(shlex.split(score["ask_user"]["install_command"])[-1]), fetch["params"])
            repeat = self._action(score, CALCULATE)
            self.assertEqual(repeat["params"]["genome_build"], "GRCh37")
            self.assertEqual(self._public_import(**fetch["params"])["status"], "completed")
            result = self.tool(CALCULATE, **repeat["params"])
            self.assertEqual(result["score_result"]["reference_distribution"]["status"], "completed")

    def test_directory_first_and_grch37_score_resume_after_liftover_setup(self):
        folder = self._import(move=True, build="GRCh37")
        self._import(["1\t200\tG\tT\t-3"], build="GRCh37")
        blocked = self._public_import(score_dir=folder)
        self.assertEqual(blocked["status"], "requires_library_install")
        retry, = blocked["next_actions"]
        self.assertEqual(retry["required_params"], ["score_dir"])
        self.assertEqual(retry["params"], {"genome_build": "GRCh37"})
        self.source.assert_not_called()
        self.addCleanup(get_liftover.cache_clear)
        path = chain_file_path("37", "38")
        path.parent.mkdir(parents=True)
        path.write_bytes(gzip.compress(IDENTITY.encode()))
        copy = self._public_import(score_dir=folder, **retry["params"])
        default = self._public_import(pgs_id=PGS_ID, genome_build="GRCh37")
        self.assertEqual(copy["reference_genotypes"]["score_variant_count"], 5)
        self.assertEqual(default["reference_genotypes"]["score_variant_count"], 1)
        self.source.reset_mock()
        self.assertEqual(self._public_import(score_dir=folder)["reference_genotypes"], copy["reference_genotypes"])
        self.assertEqual(self._public_import(pgs_id=PGS_ID)["reference_genotypes"], default["reference_genotypes"])
        self.source.assert_not_called()

    def test_reference_import_and_comparison_follow_current_lifted_coordinates(self):
        self.addCleanup(get_liftover.cache_clear)
        self._import(["1\t100\tC\tA\t1", "1\t200\tG\tT\t1", "1\t300\tG\tA\t1", "1\t400\tT\tC\t1"],
                     build="GRCh37")
        self.world.install_ancestry_panel(genome_build="GRCh37")
        self._select_approved_agi(self.world.write_person_vcf("sample.vcf"), genome_build="GRCh37")
        params = dict(pgs_id=PGS_ID, genome_build="GRCh37")
        path = chain_file_path("37", "38")
        path.parent.mkdir(parents=True)
        path.write_bytes(gzip.compress(IDENTITY.encode()))
        initial = self._public_import(**params)
        self.assertEqual(initial["reference_genotypes"]["found_variant_count"], 4)
        before = self.tool(CALCULATE, **params, **SETTINGS)["score_result"]
        self.assertEqual(before["reference_distribution"]["compared_variants"]["count"], 4)

        # A lower-scored second chain now competes for one source base.
        collision = "chain 1 chr1 1000 + 99 100 chr2 1000 + 19 20 2\n1\n\n"
        path.write_bytes(gzip.compress((IDENTITY + collision).encode()))
        changed = self.tool(CALCULATE, **params, **SETTINGS)["score_result"]
        self.assertEqual(changed["raw_weighted_score"], before["raw_weighted_score"])
        self.assertEqual(changed["reference_distribution"]["status"], "requires_reference_genotypes")
        updated = self._public_import(**params)
        self.assertEqual(updated["reference_genotypes"]["found_variant_count"], 3)
        self.assertEqual(updated["reference_genotypes"]["outside_panel_scope_variant_count"], 1)
        after = self.tool(CALCULATE, **params, **SETTINGS)["score_result"]
        self.assertEqual(after["reference_distribution"]["compared_variants"]["count"], 3)
        path.unlink()
        unavailable = self.tool(CALCULATE, **params, **SETTINGS)
        self.assertEqual(unavailable["score_result"]["raw_weighted_score"], before["raw_weighted_score"])
        reference = unavailable["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "requires_library_install")
        self.assertEqual(reference["missing_library"]["library"], "liftover-chains")
        self.assertEqual(unavailable["evidence_envelope"]["guidance"], ["blocked_missing_library:ask_user_to_install"])

    def test_public_scoring_file_imports_leave_genome_selection_to_the_caller(self):
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        path = self.world.write_scoring_file()
        with patch.object(handlers_ancestry_prs, "open_agi", side_effect=AssertionError("public import read a genome")):
            for status in ("completed", "already_installed"):
                result = self.tool("prs.import_scoring_file", scoring_file=str(path))
                self.assertEqual(result["status"], status)
                self.assertEqual(result["next_actions"], [{"action": "select_approved_genome_to_check_score_overlap"}])

    def test_invalid_or_conflicting_directory_never_falls_back_to_installed_score(self):
        folder = self._import(move=True)
        self._import()
        for params in ({"score_dir": ""}, {"score_dir": " "}, {"agi_id": "unrelated"}):
            self.assertEqual(self._public_import(pgs_id=PGS_ID, error=True, **params)["error"], "invalid_params")
        conflict = self._public_import(score_dir=folder, pgs_id="PGS999999")
        self.assertEqual(conflict["score_cache_status"]["validation"]["reason"], "pgs_id_mismatch")
        invalid = self._public_import(score_dir=str(self.root / "absent"), pgs_id=PGS_ID)
        self.assertEqual(invalid["status"], "requires_score_import")
        for blocked in (conflict, invalid):
            self.assertEqual(blocked["next_actions"], [{"action": "provide_valid_score_dir"}])
            self.assertFalse(blocked.get("ask_user"))
        self.source.assert_not_called()
