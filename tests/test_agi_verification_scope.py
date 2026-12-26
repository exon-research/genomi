"""Integrity and access across local MCP calls on a synthetic immutable AGI."""

import os
from pathlib import Path
import tempfile
from unittest import skipUnless
from unittest.mock import patch

from genomi.active_genome_index import revisions
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.analysis import analyze
from genomi.interfaces.mcp import handle_request
from genomi.operations import OperationError, call_operation
from genomi.runtime import background_jobs, context, file_digests
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


_SUPPORT = "active_genome_index.classify_genotype_support"
_VARIANT = {"chrom": "1", "pos": 100, "ref": "A", "alt": "G"}
_CHECK = "genomi.check_background_job"


def _count_digests():
    return patch.object(
        revisions, "compute_agi_artifact_sha256", wraps=revisions.compute_agi_artifact_sha256
    )


@skipUnless(os.name == "posix", "MCP descriptor sharing is POSIX-only")
def test_colliding_verification_keys_retain_distinct_digests():
    tokens = [bytes(4) + bytes([i]) * 28 for i in range(1, 6)]
    digests = [bytes([i]).hex() * 32 for i in range(1, 6)]
    with tempfile.TemporaryFile() as cache, file_digests.use_descriptor(cache.fileno()):
        for token, digest in zip(tokens[:4], digests[:4], strict=True):
            file_digests.remember(token, digest)
        assert [file_digests.lookup(token) for token in tokens] == [*digests[:4], None]
        file_digests.remember(tokens[-1], digests[-1])
        assert file_digests.lookup(tokens[-1]) == digests[-1]
        for token, digest in zip(tokens, digests, strict=True):
            assert file_digests.lookup(token) in (None, digest)


class AgiRevisionUseTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        # The detached interpreter must use the same checkout as the host.
        src = Path(__file__).resolve().parents[1] / "src"
        os.environ.update(
            PYTHONPATH=os.pathsep.join((str(src), os.getenv("PYTHONPATH", ""))),
            GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS="30",
        )
        self.source = self.genomi_home.parent / "synthetic.vcf"
        self.source.write_text(
            "##fileformat=VCFv4.2\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSynthetic\n"
            "1\t100\trs900000001\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:35:80\n"
        )
        self.tool(
            "genomi.parse_source", source=str(self.source), genome_build="GRCh38",
            set_default_user=True, parallel_workers=1,
        )
        self.agi_record = context.active_agi_record()
        self.agi_path = Path(self.agi_record["agi_path"])
        self.agi_snapshot_id = self.agi_record["agi_snapshot_id"]

    def _worker_result(self, operation, params):
        job = background_jobs.start_operation_job(operation, params)
        check = self.tool(_CHECK, job_id=job["job_id"])
        self.assertEqual(check["status"], "completed", check)
        return job["job_id"], check["operation_result"]

    def _completed_support_job(self, **extra):
        job_id, result = self._worker_result(_SUPPORT, {**_VARIANT, **extra})
        self.assertEqual(result["agi_snapshot_id"], self.agi_snapshot_id)
        self.assertEqual(result["sample_observation"]["genotype"], "0/1")
        return job_id

    def _check_replay_denied(self, job_id):
        result = self.tool(_CHECK, job_id=job_id, error=True)
        self.assertEqual(result["error"], "background_job_context_changed")

    def test_repeated_calls_verify_once_and_recompute_evidence(self):
        with _count_digests() as hashes:
            first = self.tool(_SUPPORT, **_VARIANT)
            self.assertEqual(first["support_status"], "supported")
            self.assertEqual(first["agi_snapshot_id"], self.agi_snapshot_id)
            hashes.assert_called_once_with(self.agi_path)
            stricter = self.tool(_SUPPORT, **_VARIANT, min_depth=40)
            self.assertEqual(stricter["support_status"], "weak")
            self.assertEqual(stricter["sample_observation"]["depth"], 35)
            self.assertEqual(hashes.call_count, 1)

    def test_variant_lookup_reuses_verification_across_selected_and_explicit_reads(self):
        with _count_digests() as hashes:
            for params in ({}, {"agi_id": self.agi_record["agi_id"]}):
                result = self.tool("variant.resolve", rsid="rs900000001", **params)
                match, = result["sample_context"]["matches"]
                self.assertEqual(match["genotype"], "0/1")
                self.assertEqual(match["agi_id"], self.agi_record["agi_id"])
            self.assertEqual(self.tool(_SUPPORT, **_VARIANT)["support_status"], "supported")
            self.assertEqual(hashes.call_count, 1)

    def test_approval_lost_between_selection_and_open_is_reported(self):
        from genomi.capabilities.variant.variant_lookup import context as lookup

        describe = lookup._run_summary

        def revoke_after_selection(*args):
            summary = describe(*args)
            context.revoke_agi_access()
            return summary

        with patch.object(lookup, "_run_summary", side_effect=revoke_after_selection):
            result = self.tool("variant.resolve", rsid="rs900000001", error=True)
        self.assertEqual(result["error"], "active_genome_index_approval_required")

    def test_batch_requires_a_standalone_revision_at_every_read(self):
        def create_sidecar_after_read(*args):
            result = call_operation(*args)
            Path(f"{self.agi_path}-wal").touch()
            return result

        with patch("genomi.analysis.call_operation", side_effect=create_sidecar_after_read):
            first, blocked = analyze([(_SUPPORT, _VARIANT), (_SUPPORT, _VARIANT)])
        self.assertEqual(first["support_status"], "supported")
        self.assertEqual(blocked["error"], "active_genome_index_artifact_integrity_failed")

    def test_worker_verification_carries_over_to_inline_mcp_in_its_host(self):
        self._completed_support_job()
        with _count_digests() as hashes:
            result = self.tool(_SUPPORT, **_VARIANT, min_depth=40)
            self.assertEqual(result["support_status"], "weak")
            self.assertEqual(result["agi_snapshot_id"], self.agi_snapshot_id)
            hashes.assert_not_called()

    def test_stdio_reinitialize_checks_again_even_with_an_explicit_session(self):
        with patch.dict(os.environ, GENOMI_SESSION_ID="explicit-chat"):
            self.tool(
                "active_genome_index.approve_access",
                agi_id=self.agi_record["agi_id"], approved_by_user=True,
            )
            self.tool(_SUPPORT, **_VARIANT)
            response = handle_request(
                {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "host"}}},
                transport="stdio",
            )
            self.assertEqual(response["result"]["serverInfo"]["name"], "genomi")
            with _count_digests() as hashes:
                self.assertEqual(self.tool(_SUPPORT, **_VARIANT)["agi_snapshot_id"], self.agi_snapshot_id)
                hashes.assert_called_once_with(self.agi_path)

    def test_explicit_integrity_verification_always_reads_the_bytes(self):
        self.tool(_SUPPORT, **_VARIANT)
        with _count_digests() as hashes:
            for count in (1, 2):
                result = self.tool("active_genome_index.verify_integrity", agi_snapshot_id=self.agi_snapshot_id)
                self.assertEqual(result["integrity"], "verified")
                self.assertEqual(result["record_counts"], {"variant_call": 1})
                self.assertEqual(hashes.call_count, count)

    def test_new_session_needs_both_approval_and_fresh_verification(self):
        self.tool(_SUPPORT, **_VARIANT)
        with patch.dict(os.environ, GENOMI_SESSION_ID="another-session"), _count_digests() as hashes:
            denied = self.tool(_SUPPORT, error=True, **_VARIANT)
            self.assertEqual(denied["error"], "active_genome_index_approval_required")
            hashes.assert_not_called()
            self.tool(
                "active_genome_index.approve_access",
                agi_id=self.agi_record["agi_id"], approved_by_user=True,
            )
            self.assertEqual(self.tool(_SUPPORT, **_VARIANT)["agi_snapshot_id"], self.agi_snapshot_id)
            self.tool("active_genome_index.revoke_access")
            denied = self.tool(_SUPPORT, error=True, **_VARIANT)
            self.assertEqual(denied["error"], "active_genome_index_approval_required")
            self.assertEqual(hashes.call_count, 1)

    def test_edit_with_original_size_and_mtime_invalidates_verification(self):
        self.tool(_SUPPORT, **_VARIANT)
        before = self.agi_path.stat()
        self.agi_path.chmod(0o600)
        with self.agi_path.open("r+b") as artifact:
            artifact.seek(-1, os.SEEK_END)
            byte = artifact.read(1)[0]
            artifact.seek(-1, os.SEEK_END)
            artifact.write(bytes([byte ^ 1]))
        os.utime(self.agi_path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.agi_path.chmod(0o400)
        for _ in range(2):
            denied = self.tool(_SUPPORT, error=True, **_VARIANT)
            self.assertEqual(denied["error"], "active_genome_index_artifact_integrity_failed")

    def test_same_bytes_at_a_replaced_path_require_another_verification(self):
        self.tool(_SUPPORT, **_VARIANT)
        before = self.agi_path.stat()
        replacement = self.agi_path.with_suffix(".replacement")
        replacement.write_bytes(self.agi_path.read_bytes())
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        replacement.chmod(0o400)
        replacement.replace(self.agi_path)
        with _count_digests() as hashes:
            self.assertEqual(self.tool(_SUPPORT, **_VARIANT)["agi_snapshot_id"], self.agi_snapshot_id)
            hashes.assert_called_once_with(self.agi_path)

    def _replace_file_under_snapshot(self):
        replacement = self.agi_path.with_suffix(".replacement")
        replacement.write_bytes(self.agi_path.read_bytes())
        replacement.chmod(0o400)
        replacement.replace(self.agi_path)

    def test_reader_rejects_replacement_even_with_identical_embedded_identity(self):
        for need in ActiveGenomeIndexNeed:
            with self.subTest(need=need):
                reader = open_reader(
                    self.agi_path, need=need, expected_snapshot_id=self.agi_snapshot_id,
                    expected_artifact_sha256=self.agi_record["agi_artifact_sha256"],
                )
                self._replace_file_under_snapshot()
                with self.assertRaises(revisions.ActiveGenomeIndexArtifactIntegrityError):
                    reader.query_rsid("rs900000001")

    def test_path_only_reopen_rejects_replacement_before_recording_support(self):
        from genomi.evidence.store.clinvar_query import query_genotype_support
        from genomi.operations.registry import handlers_vcf_variant

        resolve = handlers_vcf_variant._with_context

        def replace_after_resolution(*args, **kwargs):
            resolved = resolve(*args, **kwargs)
            self._replace_file_under_snapshot()
            return resolved

        with patch.object(handlers_vcf_variant, "_with_context", side_effect=replace_after_resolution):
            result = self.tool(_SUPPORT, error=True, **_VARIANT)
        self.assertEqual(result["error"], "active_genome_index_artifact_integrity_failed")
        self.assertEqual(query_genotype_support(self.agi_record["evidence_db"], **_VARIANT)["count"], 0)

    def test_changed_snapshot_with_same_path_and_digest_is_rejected(self):
        self.tool(_SUPPORT, **_VARIANT)
        registry = context.load_registry()
        other = "agi-snapshot-sha256-" + "f" * 64
        pin = registry["agi_revisions"].pop(self.agi_snapshot_id)
        registry["agi_revisions"][other] = {**pin, "agi_snapshot_id": other}
        registry["agis"][self.agi_record["agi_id"]]["agi_snapshot_id"] = other
        context.save_registry(registry)
        denied = self.tool(_SUPPORT, error=True, **_VARIANT)
        self.assertEqual(denied["error"], "active_genome_index_artifact_integrity_failed")

    def test_changed_registry_pin_invalidates_worker_result_and_next_read(self):
        job_id = self._completed_support_job()
        registry = context.load_registry()
        registry["agi_revisions"][self.agi_snapshot_id]["agi_artifact_sha256"] = "0" * 64
        context.save_registry(registry)
        denied = self.tool(_SUPPORT, error=True, **_VARIANT)
        self.assertEqual(denied["error"], "active_genome_index_artifact_integrity_failed")
        self._check_replay_denied(job_id)

    def test_removed_revision_invalidates_worker_result_and_next_read(self):
        job_id = self._completed_support_job()
        self.agi_path.unlink()
        denied = self.tool(_SUPPORT, error=True, **_VARIANT)
        self.assertEqual(denied["error"], "active_genome_index_artifact_integrity_failed")
        self._check_replay_denied(job_id)

    def _select_second_index(self):
        other = self.source.with_name("second.vcf")
        other.write_text(self.source.read_text().replace("0/1:35:80", "1/1:42:99"))
        self.tool(
            "genomi.parse_source", source=str(other), genome_build="GRCh38",
            user_nickname="Second", parallel_workers=1,
        )
        return context.active_agi_record()["agi_id"]

    def test_explicit_variant_job_depends_on_the_requested_genome_only(self):
        selected_id = self._select_second_index()
        params = {"rsid": "rs900000001", "agi_id": self.agi_record["agi_id"]}
        job_id, result = self._worker_result("variant.resolve", params)
        match, = result["sample_context"]["matches"]
        self.assertEqual(match["agi_id"], self.agi_record["agi_id"])
        self.tool("active_genome_index.revoke_access", agi_id=selected_id)
        replay = self.tool(_CHECK, job_id=job_id)["operation_result"]
        self.assertEqual(replay["sample_context"]["matches"], [match])
        self.tool("active_genome_index.revoke_access", agi_id=self.agi_record["agi_id"])
        self._check_replay_denied(job_id)

    def test_multi_index_job_checks_each_approval_on_replay(self):
        self._select_second_index()
        params = {"rsid": "rs900000001", "include_known_active_genome_indexes": True}
        job_id, result = self._worker_result("variant.resolve", params)
        observed = {m["genotype"] for m in result["sample_context"]["matches"]}
        self.assertEqual(observed, {"0/1", "1/1"})
        self.tool("active_genome_index.revoke_access", agi_id=self.agi_record["agi_id"])
        current = self.tool("variant.resolve", **params)
        self.assertEqual([m["genotype"] for m in current["sample_context"]["matches"]], ["1/1"])
        self._check_replay_denied(job_id)

    def test_pgx_job_with_known_indexes_checks_grants_even_when_active_is_disabled(self):
        self._select_second_index()
        operation = "pharmacogenomics.review_medication"

        def queued_job(include_known):
            params = {
                "drug": "synthetic", "include_active_genome_index": False,
                "include_known_active_genome_indexes": include_known,
            }
            return {
                "operation": operation, "params": params,
                "params_digest": background_jobs.operation_params_digest(operation, params),
            }

        scoped, public = queued_job(True), queued_job(False)
        background_jobs.require_job_context(scoped)
        self.tool("active_genome_index.revoke_access", agi_id=self.agi_record["agi_id"])
        background_jobs.require_job_context(public)
        with self.assertRaises(OperationError) as denied:
            background_jobs.require_job_context(scoped)
        self.assertEqual(denied.exception.code, "background_job_context_changed")

    def test_private_research_replay_requires_current_agi_approval(self):
        finding = {
            "target": {"type": "gene", "gene": "SYNTHX"},
            "source": {"title": "Synthetic", "url": "https://example.test/sample"},
            "finding": {"text": "Synthetic observation"},
        }
        call_operation("research.record", {"scope": "private", "payload": finding})
        job_id, result = self._worker_result(
            "research.query", {"scope": "private", "target_type": "gene", "gene": "SYNTHX"}
        )
        self.assertEqual(result["records"][0]["finding"]["text"], "Synthetic observation")
        self.tool("active_genome_index.revoke_access")
        self._check_replay_denied(job_id)

    def test_worker_using_registered_build_path_observes_revocation(self):
        job_id = self._completed_support_job(agi_path=self.agi_record["agi_build_path"])
        self.tool("active_genome_index.revoke_access")
        self._check_replay_denied(job_id)
        self.tool(
            "active_genome_index.approve_access",
            agi_id=self.agi_record["agi_id"], approved_by_user=True,
        )
        self._check_replay_denied(job_id)
        with _count_digests() as hashes:
            result = self.tool(_SUPPORT, **_VARIANT)
            self.assertEqual(result["support_status"], "supported")
            hashes.assert_called_once_with(self.agi_path)

    def _run_with_temporary_selection(self, operation, params):
        from genomi.runtime import job_worker

        first = context.load_context()["active_user_id"]
        self._select_second_index()
        context.select_user(first)
        job_id = "selection-during-execution"
        path = background_jobs.jobs_dir() / f"{job_id}.json"
        background_jobs.write_job(path, {
            "operation": operation, "job_id": job_id, "status": "queued", "params": params,
            "params_digest": background_jobs.operation_params_digest(operation, params),
            "context_fingerprint": background_jobs.operation_context_fingerprint(operation, params),
        })

        def temporary_selection(*args):
            # The checks before execution and after return both see the original selection.
            context.select_user("Second")
            try:
                return call_operation(*args)
            finally:
                context.select_user(first)

        with (
            patch.object(job_worker, "_install_termination_handlers"),
            patch.object(job_worker, "call_operation", side_effect=temporary_selection),
        ):
            job_worker.main(["--job", str(path)])
        return self.tool(_CHECK, job_id=job_id)

    def test_worker_blocks_a_temporary_selection_change_during_the_read(self):
        job = self._run_with_temporary_selection(_SUPPORT, dict(_VARIANT))
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["error"]["code"], "background_job_context_changed")

    def test_public_worker_stays_public_during_a_selection_change(self):
        job = self._run_with_temporary_selection(
            "variant.resolve", {"rsid": "rs900000001", "include_active_genome_index": False}
        )
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["operation_result"]["sample_context"]["count"], 0)

    def test_selection_change_between_reader_and_store_blocks_cross_profile_writes(self):
        from genomi.evidence.store.clinvar_query import query_genotype_support
        from genomi.operations.registry import handlers_vcf_variant

        first = context.load_context()["active_user_id"]
        self._select_second_index()
        second = context.active_agi_record()
        context.select_user(first)
        resolve = handlers_vcf_variant._with_context

        def select_other_store(*args, **kwargs):
            context.select_user("Second")
            return resolve(*args, **kwargs)

        with patch.object(handlers_vcf_variant, "_with_context", side_effect=select_other_store):
            denied = self.tool(_SUPPORT, error=True, **_VARIANT)
        self.assertEqual(denied["error"], "active_genome_index_snapshot_changed")
        for record in (self.agi_record, second):
            rows = query_genotype_support(record["evidence_db"], **_VARIANT)
            self.assertEqual(rows["count"], 0)

    def test_revocation_blocks_rare_triage_and_private_metadata_replay(self):
        from tests.support.personal_research import write_case

        synthetic = self.genomi_home / "additional.vcf"
        write_case(synthetic, self.genomi_home, count=3)
        self.tool(
            "genomi.parse_source", source=str(synthetic), genome_build="GRCh37",
            user_nickname="Additional", parallel_workers=1,
        )
        triage_id, triage = self._worker_result("rare_variants.triage_candidates", {})
        search_id, search = self._worker_result(
            "genomi.search_indexes", {"query": "vcf", "include_private_metadata": True}
        )
        self.assertTrue(triage["candidates"])
        self.assertEqual(search["private_metadata"]["status"], "included")
        self.tool("active_genome_index.revoke_access")
        for job_id in (triage_id, search_id):
            with self.subTest(job_id=job_id):
                self._check_replay_denied(job_id)

    def test_clinvar_blocks_another_profiles_matches_before_materialization(self):
        from genomi.operations.registry import handlers_clinvar

        first = context.load_context()["active_user_id"]
        self._select_second_index()
        resolve = handlers_clinvar._with_context

        def select_other_store(*args, **kwargs):
            context.select_user("Second")
            return resolve(*args, **kwargs)

        with patch.object(handlers_clinvar, "_with_context", side_effect=select_other_store):
            for operation in ("clinvar.match_variants", "clinvar.query_matches", "clinvar.scan_candidates"):
                with self.subTest(operation=operation):
                    context.select_user(first)
                    denied = self.tool(operation, error=True)
                    self.assertEqual(denied["error"], "active_genome_index_snapshot_changed")

    def test_implicit_pgx_without_selection_cannot_acquire_a_sample_at_dispatch(self):
        from genomi.operations.registry import handlers_pgx
        from genomi.runtime.job_context import bound_job_revisions

        context.clear_default_user()
        context.clear_active_genome_index()
        operation = "pharmacogenomics.review_medication"
        params = {"drug": "synthetic"}
        state = background_jobs.operation_context_fingerprint(operation, params)
        with bound_job_revisions(state), patch.object(
            handlers_pgx.pgx, "review_medication_interaction", return_value={"status": "completed"}
        ) as review:
            context.approve_agi_access(agi_id=self.agi_record["agi_id"])
            denied = self.tool(operation, error=True, **params)
            self.assertEqual(denied["error"], "background_job_context_changed")
            review.assert_not_called()
