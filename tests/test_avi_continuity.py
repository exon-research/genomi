"""Offline follow-ups must keep the same profile, coverage and evidence."""

import gzip
import os
from pathlib import Path
from unittest.mock import patch

from genomi.operations import OperationError, call_operation
from genomi.runtime import context
from genomi.runtime.libraries import manager
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.test_personal_effect_predictions import (
    COMPARE_OP, MATCH_OP, QUERY_OP, RECORD_OP, _AVI_V1_ROWS, _AVI_V2_ROWS, _SAMPLE_VCF, _write_avi_file,
)

SOURCE = {"source": "alphagenome_avi"}


class PredictionContinuityTests(GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.folder = Path(self._home_tmp.name)
        sample = self.folder / "one.vcf"
        sample.write_text(_SAMPLE_VCF)
        call_operation("genomi.parse_source", {"source": str(sample)})
        self.owner = context.active_agi_record()["agi_id"]
        self.install_model("v1", _AVI_V1_ROWS)
        self.matched = call_operation(MATCH_OP, {})

    def install_model(self, version, rows):
        scores = _write_avi_file(self.folder / f"avi-{version}.tsv", rows)
        installed = manager.refresh(
            "alphagenome-avi-grch38", root=self.genomi_home, force=True,
            alphagenome_avi=str(scores), alphagenome_avi_version=version,
        )
        self.assertEqual(installed["status"], "completed")

    def test_followups_preserve_profile_quality_thresholds_and_result_order(self):
        other = self.folder / "two.vcf"
        other.write_text(_SAMPLE_VCF.replace("SAMPLE1", "SAMPLE2").replace("0/1:35:99", "1/1:49:99"))
        call_operation("genomi.parse_source", {"source": str(other)})
        call_operation(MATCH_OP, {})
        second = context.active_agi_record()["agi_id"]
        self.assertNotEqual(self.owner, second)
        suggested = self.matched["evidence_envelope"]["next_actions"]
        self.assertEqual({item["params"]["agi_id"] for item in suggested}, {self.owner})
        query = {"agi_id": self.owner, "min_depth": 11, "min_genotype_quality": 41, "limit": 1}
        first = call_operation(QUERY_OP, query)
        actions = {item["operation"]: item["params"] for item in first["evidence_envelope"]["next_actions"]}
        context_result = call_operation("variant.gather_allele_context", actions["variant.gather_allele_context"])
        self.assertEqual(context_result["personal_effect_prediction"]["observation"]["depth"], 35)
        self.assertEqual({k: actions[QUERY_OP][k] for k in query}, query)
        second_page = call_operation(QUERY_OP, actions[QUERY_OP])
        self.assertEqual([first["variants"][0]["pos"], second_page["variants"][0]["pos"]], [1000, 10500])
        self.assertEqual(context.active_agi_record()["agi_id"], second)

    def test_an_incomplete_refresh_does_not_turn_unexamined_loci_into_losses(self):
        call_operation(RECORD_OP, SOURCE)
        self.install_model("v2", _AVI_V2_ROWS)
        call_operation(MATCH_OP, {"chromosomes": ["1"]})
        result = call_operation(COMPARE_OP, SOURCE)
        self.assertEqual(result["comparison_state"], "different_prediction_scope")
        env = result["evidence_envelope"]
        self.assertEqual(env["observations"]["current_chromosomes"], ["chr1"])
        retry = env["next_actions"][0]
        self.assertEqual(retry["params"]["agi_id"], self.owner)
        call_operation(retry["operation"], retry["params"])
        compared = call_operation(COMPARE_OP, SOURCE)
        self.assertEqual([r["pos"] for r in compared["no_longer_covered"]], [25000])

    def test_continuation_expires_when_verified_clinvar_membership_changes(self):
        library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        library.parent.mkdir(parents=True, exist_ok=True)

        def refresh(day):
            with gzip.open(library, "wt", encoding="utf-8") as out:
                out.write(f"##fileformat=VCFv4.2\n##fileDate=2026090{day}\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n")
                if day == 1:
                    out.write("1\t1000\t1001\tA\tG\t.\t.\tALLELEID=1001;CLNSIG=Uncertain_significance\n")
                out.write("1\t1500\t1003\tC\tA\t.\t.\tALLELEID=1003;CLNSIG=Benign\n")
                out.write("17\t10500\t1002\tG\tA\t.\t.\tALLELEID=1002;CLNSIG=Pathogenic\n")
            call_operation("clinvar.match_variants", {})

        params = {"limit": 1, "clinvar_filter": "matched_only"}
        refresh(1)
        first = call_operation(QUERY_OP, params)
        self.assertEqual(first["variants"][0]["pos"], 1000)
        refresh(2)
        with self.assertRaises(OperationError) as error:
            call_operation(QUERY_OP, {**params, "cursor": first["next_cursor"]})
        self.assertEqual(error.exception.code, "invalid_params")
        self.assertEqual(call_operation(QUERY_OP, params)["variants"][0]["pos"], 10500)

    def test_predictions_survive_two_independent_backup_and_restore_steps(self):
        call_operation(RECORD_OP, SOURCE)
        with patch.dict(os.environ):
            for number in (1, 2):
                profile = context.active_agi_record()
                target = self.folder / f"backup-{number}.agi"
                exported = call_operation("active_genome_index.export_backup", {
                    "agi_snapshot_id": profile["agi_snapshot_id"], "destination": str(target),
                    "include_personal_evidence": True, "confirmed_by_user": True,
                })
                os.environ.update(GENOMI_HOME=str(self.folder / f"home-{number}"), GENOMI_SESSION_ID=f"test-{number}")
                restored = call_operation("active_genome_index.restore_backup", {
                    "backup": str(target), "sha256": exported["sha256"], "confirmed_by_user": True,
                    "evidence_bundle": str(target.with_name(exported["evidence_bundle_file_name"])),
                    "evidence_bundle_sha256": exported["evidence_bundle_sha256"], "user_nickname": "Synthetic",
                })
                self.assertEqual(restored["restored_prediction_models"], ["alphagenome_avi"])
                self.assertEqual(call_operation(QUERY_OP, {})["returned_variant_count"], 4)
                self.assertEqual(call_operation(COMPARE_OP, SOURCE)["comparison_state"], "no_changes_found")
