"""End-to-end synthetic checks of joint evidence for repeated matched alleles."""

import gzip
import os
from pathlib import Path
from unittest import mock

from genomi.capabilities.variant.effect_prediction import personal_store
from genomi.operations import call_operation
from genomi.runtime import context as runtime_context
from genomi.runtime.libraries import manager as library_manager

from tests import test_personal_effect_predictions as fixtures
from tests.support.runtime.genomi import GenomiRuntimeTestCase


class RepeatedPredictionCalls(GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self._home_tmp.name).resolve()
        vcf = self.root / "duplicates.vcf"
        rows = [
            (10, "PASS", "0/1:5:9:PASS"),
            (10, "PASS", "1/1:75:90:LowGQ"),
            (20, "PASS", "0/1:50:4:PASS"),
            (20, "PASS", "0/1:3:99:PASS"),
            (30, "", "0/1:40:55:PASS"),
            (40, "PASS", "0/1:12:90:PASS"),
            (40, "PASS", "0/1:80:24:PASS"),
            (50, "PASS", "0/1:.:45:PASS"),
            (50, "PASS", "0/1:21:.:PASS"),
            (60, ".", "0/1:41:50:."),
            (70, "PASS", "0/1:51:10:PASS"),
            (70, "PASS", "0/1:22:40:PASS"),
            (70, "PASS", "1/1:77:90:LowDP"),
        ]
        header = fixtures._SAMPLE_VCF.split("\nchr1\t", 1)[0]
        vcf.write_text(
            header
            + "\n"
            + "".join(
                f"chr1\t{p}\t.\tA\tC\t90\t{f}\t.\tGT:DP:GQ:FT\t{s}\n"
                for p, f, s in rows
            )
        )
        call_operation("genomi.parse_source", {"source": str(vcf)})
        agi = runtime_context.active_agi_record()
        self.store = personal_store.store_path(agi["work_dir"], "alphagenome_avi")
        source = self.install_scores()
        self.result = call_operation(fixtures.MATCH_OP, {})
        self.assertEqual(self.result["score_summary"]["matched_count"], 7)
        self.avi = self.genomi_home / "resources/alphagenome/GRCh38/avi_scores.tsv.gz"
        self.avi.unlink()
        source.unlink()

    def install_scores(self):
        source = fixtures._write_avi_file(
            self.root / "calls.tsv",
            [("chr1", pos, "A", "C", 2.0, 32.0) for pos in range(10, 71, 10)],
        )
        library_manager.refresh(
            "alphagenome-avi-grch38",
            force=True,
            root=self.genomi_home,
            alphagenome_avi=str(source),
            alphagenome_avi_version="calls",
        )
        return source

    def query(self, **kwargs):
        result = call_operation(fixtures.QUERY_OP, {"sort_by": "position", **kwargs})
        return {r["pos"]: r["observation"] for r in result["variants"]}

    def test_joint_quality_and_filters_before_pagination(self):
        variants = self.query()
        self.assertEqual(list(variants), [40, 60, 70])
        self.assertEqual(
            (variants[40]["depth"], variants[40]["genotype_quality"]), (80, 24)
        )
        self.assertEqual(variants[60]["filter"], ".")
        self.assertEqual(variants[60]["genotype_filter"], ".")
        self.assertEqual(variants[70]["observation_count"], 3)
        self.assertTrue(variants[70]["has_conflict"])
        self.assertEqual(
            (variants[70]["depth"], variants[70]["genotype_quality"]), (22, 40)
        )
        self.assertEqual(list(self.query(limit=1)), [40])
        self.assertEqual(list(self.query(max_population_frequency=0.1)), [40, 60, 70])

    def test_changes_in_cutoffs_select_one_real_call_without_public_source(self):
        relaxed = self.query(pass_only=False)
        self.assertEqual(list(relaxed), [10, 30, 40, 60, 70])
        self.assertEqual(
            (relaxed[10]["genotype"], relaxed[10]["genotype_filter"]), ("1/1", "LowGQ")
        )
        self.assertFalse(relaxed[10]["is_pass"])
        self.assertFalse(relaxed[30]["is_pass"])
        self.assertTrue(relaxed[70]["is_pass"])
        strict = self.query(min_genotype_quality=80)
        self.assertEqual(list(strict), [40])
        self.assertEqual(
            (strict[40]["depth"], strict[40]["genotype_quality"]), (12, 90)
        )
        self.assertEqual(self.query(min_depth=40, min_genotype_quality=80), {})
        loose = self.query(min_depth=2, min_genotype_quality=5)
        self.assertEqual((loose[20]["depth"], loose[20]["genotype_quality"]), (3, 99))
        self.assertEqual((loose[10]["genotype"], loose[10]["depth"]), ("0/1", 5))
        unknown = self.query(include_unreported_quality=True)
        self.assertIn(
            (unknown[50]["depth"], unknown[50]["genotype_quality"]),
            [(21, None), (None, 45)],
        )

    def test_missing_quality_retry_requires_an_otherwise_eligible_allele(self):
        for params in (
            {"region": "chr1:20-20"},
            {"chrom": "chr2"},
            {"min_raw_score": 10},
            {"region": "chr1:50-50", "min_depth": 80, "min_genotype_quality": 80},
        ):
            with self.subTest(params=params):
                result = call_operation(fixtures.QUERY_OP, params)
                env = result["evidence_envelope"]
                self.assertEqual(env["observations"].get("excluded_unreported_quality_count", 0), 0)
                self.assertEqual(env.get("next_actions", []), [])
                self.assertEqual(self.query(**params, include_unreported_quality=True), {})

        result = call_operation(fixtures.QUERY_OP, {"region": "chr1:50-50", "min_depth": 80})
        env = result["evidence_envelope"]
        self.assertEqual(env["observations"]["excluded_unreported_quality_count"], 1)
        retry = env["next_actions"][0]
        recovered = call_operation(retry["operation"], retry["params"])["variants"]
        self.assertEqual([(r["pos"], r["observation"]["genotype_quality"]) for r in recovered], [(50, 45)])

    def test_missing_quality_count_respects_post_filters_before_pagination(self):
        library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        library.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(library, "wt") as out:
            out.write("##fileformat=VCFv4.2\n##fileDate=20260901\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n")
            for pos in (40, 50):
                out.write(f"1\t{pos}\t1{pos}\tA\tC\t.\t.\tALLELEID=1{pos};CLNSIG=Benign;AF_TGP=0.2\n")
        call_operation("clinvar.match_variants", {})
        for params, positions, missing, common in (
            ({"clinvar_filter": "unclassified_only"}, [60, 70], 0, 0),
            ({"clinvar_filter": "matched_only"}, [40], 1, 0),
            ({"max_population_frequency": 0.1}, [60, 70], 0, 1),
            ({"max_population_frequency": 0.3}, [40, 60, 70], 1, 0),
        ):
            with self.subTest(params=params):
                query = {"limit": 1, "sort_by": "position", **params}
                result = call_operation(fixtures.QUERY_OP, query)
                obs = result["evidence_envelope"]["observations"]
                self.assertEqual(obs.get("excluded_unreported_quality_count", 0), missing)
                self.assertEqual(obs.get("excluded_above_population_frequency_count", 0), common)
                seen = [result["variants"][0]["pos"]]
                while result["truncated"]:
                    result = call_operation(fixtures.QUERY_OP, {**query, "cursor": result["next_cursor"]})
                    seen.append(result["variants"][0]["pos"])
                self.assertEqual(seen, positions)

    def mark_previously_merged(self):
        self.assertTrue(self.store.is_file())
        with personal_store.open_writable(self.store) as db:
            db.execute(
                "update allele_predictions set depth=50, genotype_quality=99 where pos=20"
            )
            db.execute("alter table allele_predictions drop column genotype_filter")
            db.execute("alter table allele_predictions drop column repeated_calls")
            personal_store.write_metadata(db, {"schema_version": 1})

    def test_restore_previously_merged_rows_from_approved_index_only(self):
        self.mark_previously_merged()
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=AssertionError("unexpected network call"),
        ):
            self.assertEqual(
                call_operation(fixtures.QUERY_OP, {})["status"], "not_materialized"
            )
            rebound = call_operation(fixtures.MATCH_OP, {})
            self.assertEqual(rebound["status"], "completed")
            self.assertEqual(list(self.query()), [40, 60, 70])
            self.assertEqual(list(self.query(min_genotype_quality=80)), [40])

    def test_recovery_actions_keep_partial_scope_after_portable_restore(self):
        source = self.install_scores()
        call_operation(fixtures.MATCH_OP, {"chromosomes": ["1"], "force": True})
        self.mark_previously_merged()
        profile = runtime_context.active_agi_record()
        snapshot = {"source": "alphagenome_avi"}

        def check_recovery():
            inventory = call_operation("active_genome_index.summarize", {})["personal_predictions"]["alphagenome_avi"]
            self.assertEqual(inventory["status"], "not_materialized")
            self.assertEqual(inventory["matched_chromosomes"], ["chr1"])
            for op in (fixtures.QUERY_OP, fixtures.RECORD_OP, fixtures.COMPARE_OP):
                result = call_operation(op, {} if op == fixtures.QUERY_OP else snapshot)
                self.assertEqual(result["status"], "not_materialized")
                action = result["evidence_envelope"]["next_actions"][0]
                self.assertEqual(action["operation"], fixtures.MATCH_OP)
                self.assertEqual(action["params"]["chromosomes"], ["chr1"])
                self.assertEqual(action["params"]["agi_id"], runtime_context.active_agi_record()["agi_id"])
            return action

        check_recovery()
        self.avi.unlink()
        source.unlink()
        backup = self.root / "partial.agi"
        exported = call_operation("active_genome_index.export_backup", {
            "agi_snapshot_id": profile["agi_snapshot_id"], "destination": str(backup),
            "include_personal_evidence": True, "confirmed_by_user": True,
        })
        with mock.patch.dict(os.environ, GENOMI_HOME=str(self.root / "restored"), GENOMI_SESSION_ID="restored"):
            call_operation("active_genome_index.restore_backup", {
                "backup": str(backup), "sha256": exported["sha256"], "confirmed_by_user": True,
                "evidence_bundle": str(backup.with_name(exported["evidence_bundle_file_name"])),
                "evidence_bundle_sha256": exported["evidence_bundle_sha256"], "user_nickname": "Synthetic",
            })
            retry = check_recovery()
            result = call_operation(retry["operation"], retry["params"])
            self.assertEqual(result["materialization_state"], "reused_personal_store")
            self.assertEqual(result["matched_chromosomes"], ["chr1"])
            self.assertEqual(list(self.query()), [40, 60, 70])
            self.assertEqual(call_operation(fixtures.RECORD_OP, snapshot)["snapshot_state"], "snapshot_recorded")
            compared = call_operation(fixtures.COMPARE_OP, snapshot)
            self.assertEqual(compared["comparison_state"], "library_unchanged_since_snapshot")
            self.assertEqual(compared["evidence_envelope"]["next_actions"][0]["params"]["chromosomes"], ["chr1"])
