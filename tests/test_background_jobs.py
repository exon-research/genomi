from __future__ import annotations

import os
from unittest import mock

from genomi.runtime import background_jobs
from genomi.runtime import context as runtime_context

from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


class BackgroundContinuationTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def test_polling_from_the_envelope_keeps_the_requested_view(self) -> None:
        operation = "sequence.translate"
        params = {"sequence": "ATG"}
        job_id = "queued-translation"
        background_jobs.write_job(
            background_jobs.jobs_dir() / f"{job_id}.json",
            {
                "operation": operation, "params": params, "status": "queued", "job_id": job_id,
                "params_digest": background_jobs.operation_params_digest(operation, params),
                "created_at": background_jobs.utc_now(),
            },
        )
        with mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1", GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS="0"):
            for view in ({"view": "compact"}, {}):
                pending = self.tool("genomi.invoke", tool=operation, params=params, **view)
                for _ in range(2):
                    self.assertEqual(pending["status"], "in_progress")
                    action = pending["evidence_envelope"]["next_actions"][0]
                    self.assertEqual(action["params"], {"job_id": job_id, **view})
                    self.assertEqual(pending["check"], {"operation": action["operation"], "params": action["params"]})
                    pending = self.tool(action["operation"], **action["params"])


class BackgroundJobTests(GenomiRuntimeTestCase):
    def test_digest_includes_active_agi_for_private_reads(self) -> None:
        agi_a = {
            "agi_id": "agi-a",
            "sample_slug": "sample-a",
            "status": "parsed",
            "agi_path": str(self.genomi_home / "a.active-genome-index.sqlite"),
        }
        agi_b = {
            "agi_id": "agi-b",
            "sample_slug": "sample-b",
            "status": "parsed",
            "agi_path": str(self.genomi_home / "b.active-genome-index.sqlite"),
        }
        runtime_context.save_registry({"agis": {"agi-a": agi_a, "agi-b": agi_b}, "users": {}})
        runtime_context.save_context({"active_agi_id": "agi-a", "agis": {"agi-a": agi_a, "agi-b": agi_b}})
        direct_a = background_jobs.operation_params_digest("active_genome_index.summarize", {})
        invoke_a = background_jobs.operation_params_digest(
            "genomi.invoke",
            {"tool": "health_markers.review_genome", "params": {}},
        )

        runtime_context.save_context({"active_agi_id": "agi-b", "agis": {"agi-a": agi_a, "agi-b": agi_b}})
        direct_b = background_jobs.operation_params_digest("active_genome_index.summarize", {})
        invoke_b = background_jobs.operation_params_digest(
            "genomi.invoke",
            {"tool": "health_markers.review_genome", "params": {}},
        )

        self.assertNotEqual(direct_a, direct_b)
        self.assertNotEqual(invoke_a, invoke_b)
        self.assertEqual(
            background_jobs.operation_params_digest("genomi.list_resources", {}),
            background_jobs.operation_params_digest("genomi.list_resources", {}),
        )

    def test_find_latest_job_filters_by_status_and_digest(self) -> None:
        digest = background_jobs.operation_params_digest("pharmacogenomics.run_pharmcat", {"agi_id": "agi-a"})
        root = background_jobs.jobs_dir()
        older = {
            "job_id": "older",
            "operation": "pharmacogenomics.run_pharmcat",
            "params_digest": digest,
            "status": "completed",
            "created_at": "2026-06-07T00:00:00+00:00",
        }
        newer = {
            "job_id": "newer",
            "operation": "pharmacogenomics.run_pharmcat",
            "params_digest": digest,
            "status": "completed",
            "created_at": "2026-06-07T00:01:00+00:00",
        }
        running = {
            "job_id": "running",
            "operation": "pharmacogenomics.run_pharmcat",
            "params_digest": digest,
            "status": "running",
            "created_at": "2026-06-07T00:02:00+00:00",
        }
        background_jobs.write_job(root / "older.json", older)
        background_jobs.write_job(root / "newer.json", newer)
        background_jobs.write_job(root / "running.json", running)

        completed = background_jobs.find_latest_job(
            "pharmacogenomics.run_pharmcat",
            digest,
            statuses={"completed"},
        )
        active = background_jobs.find_active_job("pharmacogenomics.run_pharmcat", digest)

        self.assertEqual(completed["job_id"], "newer")
        self.assertEqual(active["job_id"], "running")

    def test_first_lookup_reads_only_relevant_jobs_and_verifies_colliding_prefixes(self) -> None:
        target = "health_markers.review_genome"
        same_prefix = "health.markers_review_genome"
        digest = background_jobs.operation_params_digest(target, {})
        for operation in ("clinvar.scan_candidates", same_prefix, target):
            job_id = background_jobs._new_job_id(operation)
            background_jobs.write_job(
                background_jobs.jobs_dir() / f"{job_id}.json",
                {"operation": operation, "params_digest": digest, "job_id": job_id,
                 "status": "queued", "created_at": "1" if operation == target else "2"},
            )
        with mock.patch.object(background_jobs, "read_job", wraps=background_jobs.read_job) as read:
            job = background_jobs.find_active_job(target, digest)
        self.assertEqual((job["operation"], read.call_count), (target, 2))
        self.assertEqual(background_jobs.find_active_job(same_prefix, digest)["operation"], same_prefix)

    def test_active_lookup_refreshes_replaced_files_and_keeps_completed_results_available(self) -> None:
        operation = "genomi.list_resources"
        digest = background_jobs.operation_params_digest(operation, {})
        root = background_jobs.jobs_dir()
        job = {"operation": operation, "params_digest": digest, "params": {}}
        for index in range(4):
            background_jobs.write_job(
                root / f"done-{index}.json",
                {**job, "job_id": f"done-{index}", "status": "completed", "created_at": str(index)},
            )
        self.assertIsNone(background_jobs.find_active_job(operation, digest))
        background_jobs.write_job(root / "done-2.json", {**job, "job_id": "done-2", "status": "queued"})
        with mock.patch.object(background_jobs, "read_job", wraps=background_jobs.read_job) as read:
            active = background_jobs.find_active_job(operation, digest)
        self.assertEqual((active["job_id"], read.call_count), ("done-2", 1))
        latest = background_jobs.find_latest_job(operation, digest, statuses={"completed"})
        self.assertEqual(latest["job_id"], "done-3")

    def test_wait_observes_early_completion_and_respects_short_deadline(self) -> None:
        operation = "genomi.list_resources"
        job = {
            "job_id": "short",
            "status": "queued",
            "operation": operation,
            "params_digest": background_jobs.operation_params_digest(operation, {}),
            "params": {},
        }
        path = background_jobs.jobs_dir() / "short.json"

        def advance(seconds: float) -> None:
            nonlocal elapsed
            elapsed += seconds
            if elapsed >= finish_at:
                background_jobs.write_job(path, {**job, "status": "completed", "result": {"count": 1}})

        for finish_at in (0.04, 1.04):
            with self.subTest(finish_at=finish_at), mock.patch.object(background_jobs, "time") as clock:
                elapsed = 0.0
                background_jobs.write_job(path, job)
                clock.monotonic.side_effect = lambda: elapsed
                clock.sleep.side_effect = advance
                pending = background_jobs.wait_for_job("short", timeout_seconds=0.01)
                self.assertEqual(pending["status"], "queued")
                self.assertAlmostEqual(elapsed, 0.01)
                finished = background_jobs.wait_for_job("short", timeout_seconds=2)
                self.assertEqual(finished["result"], {"count": 1})
                self.assertLess(elapsed - finish_at, 0.06)
