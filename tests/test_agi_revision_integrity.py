from __future__ import annotations

import contextlib
import os
import re
import shutil
import sqlite3
import stat
from pathlib import Path
from unittest import mock

import pytest

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.active_genome_index.identity import read_agi_snapshot_identity
from genomi.active_genome_index.revisions import compute_agi_artifact_sha256
from genomi.active_genome_index import reader as agi_reader_module
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.analysis import analyze
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context as runtime_context
from genomi.lab import agi_authority

from tests.support.runtime.genomi import GenomiRuntimeTestCase


class ActiveGenomeIndexRevisionIntegrityTests(GenomiRuntimeTestCase):
    def setUp(self) -> None:
        super().setUp()
        agi_authority._reset_investigation_agi_authorization_epoch_for_testing()
        self.addCleanup(
            agi_authority._reset_investigation_agi_authorization_epoch_for_testing
        )
        source_path = self.genomi_home / "integrity-patient.vcf"
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_text(
            "##fileformat=VCFv4.2\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tPatient\n"
            "1\t100\trs900000001\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:31:99\n",
            encoding="utf-8",
        )
        build_path = self.genomi_home / "integrity-patient.sqlite"
        create_active_genome_index(
            source_path,
            build_path,
            genome_build="GRCh38",
            reuse_existing=False,
        )
        call_operation(
            "active_genome_index.assign_user_genome",
            {
                "nickname": "Integrity patient",
                "source": str(source_path),
                "agi_path": str(build_path),
                "genome_build": "GRCh38",
            },
        )
        context = call_operation("genomi.describe_context")
        self.user_id = str(context["active_user_id"])
        self.agi_id = str(context["active_agi_id"])
        self.snapshot_id = str(context["active_agi_snapshot_id"])
        self.revision = runtime_context.load_registry()["agi_revisions"][
            self.snapshot_id
        ]
        self.revision_path = Path(str(self.revision["agi_path"]))

    def test_registry_pins_exact_revision_artifact_sha256(self) -> None:
        digest = str(self.revision["agi_artifact_sha256"])

        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        assert digest == compute_agi_artifact_sha256(self.revision_path)
        assert not bool(self.revision_path.stat().st_mode & stat.S_IWUSR)

    def test_verified_reader_hashes_artifact_once_for_multiple_queries(self) -> None:
        with mock.patch.object(
            agi_reader_module,
            "verify_immutable_agi_revision",
            wraps=agi_reader_module.verify_immutable_agi_revision,
        ) as verify:
            reader = open_reader(
                self.revision_path,
                need=ActiveGenomeIndexNeed.VARIANT,
                expected_artifact_sha256=str(
                    self.revision["agi_artifact_sha256"]
                ),
                expected_snapshot_id=self.snapshot_id,
            )
            assert len(reader.query_rsid("rs900000001")) == 1
            assert len(reader.query_rsid("rs900000001")) == 1
            reader.ensure_ready()

        assert verify.call_count == 1

    def test_evidence_batch_reuses_only_an_unchanged_verified_revision(self):
        runtime_context.approve_agi_access(agi_id=self.agi_id)
        calls = [
            ("active_genome_index.classify_genotype_support",
             {"chrom": "1", "pos": 100, "ref": "A", "alt": "G"}),
            ("variant.resolve", {"rsid": "rs900000001"}),
        ]
        with mock.patch.object(agi_reader_module, "verify_immutable_agi_revision",
                               wraps=agi_reader_module.verify_immutable_agi_revision) as verify:
            support, lookup = analyze(calls)
            assert support["support_status"] == "supported"
            assert support["agi_snapshot_id"] == self.snapshot_id
            assert support["defaults_applied"] and lookup["evidence_envelope"]
            assert verify.call_count == 1
            analyze(calls)
            assert verify.call_count == 2

    def test_evidence_batch_rechecks_access_and_revision_between_items(self):
        calls = [("variant.resolve", {"rsid": "rs900000001", "include_active_genome_index": True})] * 2
        for change, code in (
            (runtime_context.revoke_agi_access, "active_genome_index_approval_required"),
            (self._tamper_variant_row, "active_genome_index_artifact_integrity_failed"),
        ):
            runtime_context.approve_agi_access(agi_id=self.agi_id)

            def change_after_first(*args):
                result = call_operation(*args)
                change()
                return result

            with mock.patch("genomi.analysis.call_operation", side_effect=change_after_first):
                first, second = analyze(calls)
            assert first["evidence_envelope"]
            assert second["error"] == code
            assert second["evidence_envelope"]

    def test_batch_keeps_one_snapshot_across_approved_selection_change(self):
        runtime_context.approve_agi_access(agi_id=self.agi_id)
        path = self.genomi_home / "second.vcf"
        path.write_text(
            "##fileformat=VCFv4.2\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tPatient\n"
            "1\t100\trs900000001\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t1/1:31:99\n"
        )
        call_operation("genomi.parse_source", {"source": str(path), "genome_build": "GRCh38",
                                               "user_nickname": "Second"})
        snapshot = runtime_context.active_agi_record()["agi_snapshot_id"]

        def switch_after_first(*args):
            result = call_operation(*args)
            runtime_context.select_user("Integrity patient")
            return result

        request = ("active_genome_index.classify_region_callability", {"region": "1:100-100"})
        with mock.patch("genomi.analysis.call_operation", side_effect=switch_after_first):
            first, blocked = analyze([request, request])
        assert first["agi_snapshot_id"] == snapshot
        assert blocked["error"] == "active_genome_index_snapshot_changed"
        assert analyze([request])[0]["agi_snapshot_id"] == self.snapshot_id

    def test_evidence_batch_validates_all_contracts_before_dispatch(self):
        with mock.patch("genomi.analysis.call_operation") as run:
            for bad in (("variant.resolve",), ("genomi.install", {}), ("variant.resolve", {"unsupported_argument": 1})):
                with pytest.raises(OperationError) as error:
                    analyze([("variant.resolve", {"rsid": "rs900000001"}), bad])
                assert error.value.code == "invalid_params"
            assert run.call_count == 0

    def test_session_read_rejects_row_tamper_with_identity_unchanged(self) -> None:
        runtime_context.approve_agi_access(agi_id=self.agi_id)
        identity_before = read_agi_snapshot_identity(self.revision_path)
        self._tamper_variant_row()

        assert read_agi_snapshot_identity(self.revision_path) == identity_before
        with pytest.raises(OperationError) as raised:
            call_operation("variant.resolve", {"rsid": "rs900000001"})
        assert raised.value.code == "active_genome_index_artifact_integrity_failed"

    def test_investigation_authorization_rechecks_bytes_before_use(self) -> None:
        handle = agi_authority.issue_investigation_agi_authorization(
            workspace_session_id="workspace-integrity",
            user_id=self.user_id,
            investigation_id="investigation-integrity",
            patient_molecular_snapshot_id="molecular-snapshot-integrity",
            consent_receipt_id="consent-integrity",
            agi_id=self.agi_id,
            agi_snapshot_id=self.snapshot_id,
            purpose="Investigate a synthetic disease",
            genomic_scope={
                "operation": "variant.resolve",
                "rsid": "rs900000001",
            },
        )
        identity_before = read_agi_snapshot_identity(self.revision_path)
        self._tamper_variant_row()

        assert read_agi_snapshot_identity(self.revision_path) == identity_before
        with pytest.raises(
            agi_authority.InvestigationAgiAuthorizationError
        ) as raised:
            params = {"rsid": "rs900000001"}
            execution_context = (
                agi_authority.execution_context_for_investigation_authorization(
                    handle,
                    operation="variant.resolve",
                    params=params,
                )
            )
            call_operation(
                "variant.resolve",
                params,
                execution_context=execution_context,
            )
        assert raised.value.code == "investigation_agi_authorization_context_mismatch"

    def _tamper_variant_row(self) -> None:
        tampered_path = self.revision_path.with_suffix(".tampered.sqlite")
        shutil.copyfile(self.revision_path, tampered_path)
        os.chmod(tampered_path, 0o600)
        try:
            with contextlib.closing(sqlite3.connect(tampered_path)) as connection:
                connection.execute("pragma journal_mode = delete")
                connection.execute(
                    "update records set genotype = '1/1' where rsid = 'rs900000001'"
                )
                connection.commit()
            os.replace(tampered_path, self.revision_path)
        finally:
            tampered_path.unlink(missing_ok=True)
            os.chmod(self.revision_path, 0o400)
