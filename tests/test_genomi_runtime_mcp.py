from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest import mock

from genomi.interfaces.cli import build_parser
from genomi.interfaces.mcp import handle_request
from genomi.interfaces.presentation import present_result
from genomi.operations import OperationError, call_operation
from genomi.runtime import background_jobs

from tests.support.runtime.genomi import (
    DEFAULT_TASK_ENTRY_TOOLS,
    GenomiRuntimeTestCase,
)


class GenomiRuntimeMcpTests(GenomiRuntimeTestCase):
    def test_cli_help_and_stdio_ignore_inherited_http_port(self) -> None:
        env = dict(os.environ, PORT="unset", GENOMI_MCP_TRANSPORT="stdio")
        command = [sys.executable, "-m", "genomi"]
        help_text = subprocess.run([*command, "--help"], env=env, text=True, capture_output=True, check=True)
        self.assertIn("genomi", help_text.stdout)
        ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        server = subprocess.run([*command, "serve"], env=env, input=ping + "\n", text=True, capture_output=True, check=True)
        self.assertEqual(json.loads(server.stdout), {"jsonrpc": "2.0", "id": 1, "result": {}})

    def test_cli_explicit_http_port_overrides_environment(self) -> None:
        with mock.patch.dict(os.environ, PORT="unset"), mock.patch("genomi.interfaces.mcp.serve_http", return_value=0) as serve:
            args = build_parser().parse_args(["serve", "--transport", "http", "--host", "localhost", "--port", "0"])
            with self.assertRaises(SystemExit) as exit_code:
                args.func(args)
            self.assertEqual(exit_code.exception.code, 0)
            serve.assert_called_once_with(host="localhost", port=0)

    def test_mcp_lists_genomi_tools(self) -> None:
        response = handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})

        self.assertIsNotNone(response)
        assert response is not None
        tools = response["result"]["tools"]
        names = {tool["name"] for tool in tools}
        self.assertEqual(names, DEFAULT_TASK_ENTRY_TOOLS)
        self.assertIn("genomi.parse_source", names)
        self.assertIn("genomi.invoke", names)
        journal = response["result"]["capability_index"]["journal"]
        self.assertTrue(journal["default_complete"])
        self.assertTrue(all(tool["annotations"]["discoveryRole"] in {"entry_tool", "capability_index", "focused_tool"} for tool in tools))

        # Explicit capability filter still works for CLI debug / direct browsing.
        expanded = handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"capability": "pharmacogenomics"}}
        )
        assert expanded is not None
        expanded_tools = expanded["result"]["tools"]
        expanded_names = {tool["name"] for tool in expanded["result"]["tools"]}
        self.assertIn("pharmacogenomics.run_pharmcat", expanded_names)
        self.assertTrue(all(tool["annotations"]["toolCapability"] == "pharmacogenomics" for tool in expanded_tools))
        self.assertTrue(all(tool["inputSchema"]["type"] == "object" for tool in expanded_tools))
        self.assertEqual(
            expanded["result"]["skill_context"]["capabilities"],
            ["pharmacogenomics"],
        )
        self.assertTrue(
            expanded["result"]["skill_context"]["documents"][0]["content"]
        )

        ns_response = handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"namespace": "active_genome_index"}}
        )
        assert ns_response is not None
        ns_names = {tool["name"] for tool in ns_response["result"]["tools"]}
        self.assertIn("active_genome_index.summarize", ns_names)
        self.assertIn("active_genome_index.classify_callset_qc", ns_names)

    def test_cli_discovery_accepts_public_selectors_and_rejects_empty_filters(self):
        parser = build_parser()
        for option in ("--capability", "--namespace"):
            discovery = parser.parse_args(["tools", option, "genomi"])
            self.assertIn("genomi.list_resources", {t["name"] for t in discovery.func(discovery)["tools"]})
            for blank in ("", " "):
                with self.subTest(selector=option, blank=blank), self.assertRaises(OperationError) as err:
                    invalid = parser.parse_args(["tools", option, blank])
                    invalid.func(invalid)
                self.assertEqual(err.exception.code, "invalid_params")

    def test_direct_tools_are_not_dispatched_through_invoke(self):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
        with mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1"), \
                mock.patch.object(background_jobs, "start_operation_job") as start:
            reply = handle_request(dict(request, params={
                "name": "genomi.invoke", "arguments": {"tool": "journal.summarize", "params": {}}
            }), transport="stdio")["result"]
            self.assertEqual(json.loads(reply["content"][0]["text"])["error"], "tool_not_dispatchable")
            start.assert_not_called()

    def test_mcp_rejects_unknown_capability_or_namespace(self) -> None:
        unknown_namespace = handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"namespace": "everything"}}
        )
        self.assertIsNotNone(unknown_namespace)
        assert unknown_namespace is not None
        self.assertEqual(unknown_namespace["error"]["code"], -32602)
        self.assertIn("namespace must be one of", unknown_namespace["error"]["message"])

        unknown_capability = handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"capability": "everything"}}
        )
        self.assertIsNotNone(unknown_capability)
        assert unknown_capability is not None
        self.assertEqual(unknown_capability["error"]["code"], -32602)
        self.assertIn("capability must be one of", unknown_capability["error"]["message"])

    def test_mcp_tool_call_returns_json_text(self) -> None:
        response = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "genomi.list_resources", "arguments": {}},
            }
        )

        self.assertIsNotNone(response)
        assert response is not None
        content = response["result"]["content"][0]
        self.assertEqual(content["type"], "text")
        payload = json.loads(content["text"])
        self.assertEqual(set(payload), {"context_policy", "host_response_profiles", "local_runtime", "resource_groups", "toolset_disclosure"})
        self.assertIn("resource_groups", payload)

    def test_resource_listing_presents_every_library_and_each_source_once(self) -> None:
        resources = call_operation("genomi.list_resources", {})

        presented = present_result("genomi.list_resources", resources)

        self.assertEqual(
            [row["library"] for row in presented["resource_groups"]["public_libraries"]],
            [row["library"] for row in resources["resource_groups"]["public_libraries"]],
        )
        sources = presented["resource_groups"]["evidence_sources"]
        catalog = call_operation("research.list_sources", {})
        self.assertEqual(
            [source["source_id"] for source in sources],
            [source["source_id"] for source in catalog["sources"]],
        )
        self.assertEqual(
            sources[0],
            {
                key: catalog["sources"][0][key]
                for key in ("source_id", "title", "best_for", "genomi_operations")
            },
        )

    def test_library_inventory_presents_one_row_per_library(self) -> None:
        inventory = call_operation("genomi.check_libraries", {})

        presented = present_result("genomi.check_libraries", inventory)

        self.assertEqual(
            [row["library"] for row in presented["libraries"]],
            [row["library"] for row in inventory["libraries"]],
        )
        for row, original in zip(presented["libraries"], inventory["libraries"]):
            self.assertEqual(row["installed"], original["installed"])
            if not row["installed"]:
                self.assertEqual(row["install_command"], original["install_command"])

    def test_context_without_a_genome_presents_live_session_state(self) -> None:
        presented = present_result("genomi.describe_context", call_operation("genomi.describe_context", {}))

        self.assertEqual(
            set(presented),
            {
                "context_scope",
                "context_policy",
                "active_genome_index_access",
                "has_active_genome_index",
                "selection_source",
                "default_auto_selected",
                "active_genome_index_registry",
                "active_response_profile",
            },
        )
        self.assertEqual(presented["context_policy"], {"mode": "explicit", "implicit_artifact_selection": False})
        self.assertEqual(presented["selection_source"], "public_only")
        self.assertEqual(presented["active_genome_index_registry"]["known_agi_count"], 0)
        self.assertEqual(presented["active_response_profile"]["id"], "eli5")

    def test_cli_call_returns_presented_shape(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["call", "genomi.list_resources"])
        payload = args.func(args)

        self.assertEqual(set(payload), {"context_policy", "host_response_profiles", "local_runtime", "resource_groups", "toolset_disclosure"})
        self.assertIn("resource_groups", payload)

    def test_cli_call_debug_raw_returns_raw_dict(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["call", "genomi.list_resources", "--debug-raw"])
        payload = args.func(args)

        self.assertEqual(set(payload), {"context_policy", "host_response_profiles", "local_runtime", "resource_groups", "toolset_disclosure"})
        self.assertIn("resource_groups", payload)
        # debug-raw bypasses present_result entirely.
        self.assertNotIn("disclosure", payload)

    def test_mcp_tool_call_returns_in_progress_background_job_after_timeout(self) -> None:
        running_job = {
            "job_id": "runtime-list-resources-test",
            "operation": "genomi.list_resources",
            "status": "running",
            "created_at": "2026-05-20T00:00:00+00:00",
            "started_at": "2026-05-20T00:00:00+00:00",
            "pid": 123,
        }
        with (
            mock.patch.dict(os.environ, {"GENOMI_MCP_BACKGROUND": "1", "GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS": "0.01"}),
            mock.patch("genomi.interfaces.mcp.background_jobs.start_operation_job", return_value=running_job) as start_job,
            mock.patch("genomi.interfaces.mcp.background_jobs.wait_for_job", return_value=running_job) as wait_job,
        ):
            response = handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "genomi.list_resources", "arguments": {}},
                }
            )

        self.assertIsNotNone(response)
        assert response is not None
        start_job.assert_called_once_with("genomi.list_resources", {})
        wait_job.assert_called_once_with("runtime-list-resources-test", timeout_seconds=0.01)
        payload = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(payload["status"], "in_progress")
        self.assertEqual(payload["job_id"], "runtime-list-resources-test")
        self.assertEqual(payload["check"]["operation"], "genomi.check_background_job")
        self.assertEqual(payload["evidence_envelope"]["operation"], "genomi.list_resources")
        self.assertEqual(payload["evidence_envelope"]["finding_state"], "materialization_incomplete")
        self.assertIn("in_progress:poll_runtime_check_background_job", payload["evidence_envelope"]["guidance"])
        self.assertEqual(payload["evidence_envelope"]["next_actions"][0]["operation"], "genomi.check_background_job")

    def test_operation_error_json_uses_evidence_envelope_contract(self) -> None:
        payload = OperationError("invalid_params", "missing required input").to_json(operation="genomi.list_resources")

        self.assertEqual(payload["status"], "invalid_params")
        self.assertEqual(payload["evidence_envelope"]["operation"], "genomi.list_resources")
        self.assertEqual(payload["evidence_envelope"]["finding_state"], "not_assessed")
        self.assertIn("invalid_input:fix_params_before_retry", payload["evidence_envelope"]["guidance"])

    def test_mcp_failed_background_job_uses_evidence_envelope_contract(self) -> None:
        failed_job = {
            "job_id": "runtime-list-resources-failed",
            "operation": "genomi.list_resources",
            "status": "failed",
            "error": {"code": "background_job_failed", "message": "worker stopped"},
        }
        with (
            mock.patch.dict(os.environ, {"GENOMI_MCP_BACKGROUND": "1"}),
            mock.patch("genomi.interfaces.mcp.background_jobs.start_operation_job", return_value=failed_job),
            mock.patch("genomi.interfaces.mcp.background_jobs.wait_for_job", return_value=failed_job),
        ):
            response = handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 55,
                    "method": "tools/call",
                    "params": {"name": "genomi.list_resources", "arguments": {}},
                }
            )

        self.assertIsNotNone(response)
        assert response is not None
        self.assertTrue(response["result"]["isError"])
        payload = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(payload["status"], "background_job_failed")
        self.assertEqual(payload["evidence_envelope"]["operation"], "genomi.list_resources")
        self.assertIn("operation_failed:inspect_error_before_retry", payload["evidence_envelope"]["guidance"])

    def test_mcp_tool_call_presents_background_result_when_completed_quickly(self) -> None:
        raw_result = call_operation("genomi.list_resources")
        completed_job = {
            "job_id": "runtime-list-resources-done",
            "operation": "genomi.list_resources",
            "status": "completed",
            "result": json.loads(json.dumps(raw_result, sort_keys=True)),
        }
        with (
            mock.patch.dict(os.environ, {"GENOMI_MCP_BACKGROUND": "1"}),
            mock.patch("genomi.interfaces.mcp.background_jobs.start_operation_job", return_value=completed_job),
            mock.patch("genomi.interfaces.mcp.background_jobs.wait_for_job", return_value=completed_job),
        ):
            response = handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "genomi.list_resources", "arguments": {}},
                }
            )

        self.assertIsNotNone(response)
        assert response is not None
        payload = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(set(payload), {"context_policy", "host_response_profiles", "local_runtime", "resource_groups", "toolset_disclosure"})
        self.assertIn("resource_groups", payload)

        self.assertEqual(list(payload)[:2], ["context_policy", "toolset_disclosure"])
        self.assertEqual(
            payload["toolset_disclosure"]["invoke_by_skill"],
            raw_result["toolset_disclosure"]["invoke_by_skill"],
        )

    def test_runtime_check_background_job_waits_for_a_running_job_to_finish(self) -> None:
        job_id = "runtime-list-resources-running"
        job_path = background_jobs.jobs_dir() / f"{job_id}.json"
        job = {
            "job_id": job_id,
            "operation": "genomi.list_resources",
            "params": {},
            "params_digest": background_jobs.operation_params_digest("genomi.list_resources", {}),
            "status": "running",
            "created_at": "2026-05-20T00:00:00+00:00",
            "started_at": "2026-05-20T00:00:00+00:00",
            "heartbeat_at": background_jobs.utc_now(),
            "pid": os.getpid(),
        }
        background_jobs.write_job(job_path, job)
        finish = threading.Timer(
            0.6,
            lambda: background_jobs.write_job(
                job_path, {**job, "status": "completed", "result": {"status": "completed", "resource_groups": []}}
            ),
        )
        finish.start()
        try:
            result = call_operation("genomi.check_background_job", {"job_id": job_id})
        finally:
            finish.cancel()
            finish.join()

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["operation_result"]["status"], "completed")

    def test_runtime_check_background_job_returns_presented_result(self) -> None:
        job_id = "runtime-list-resources-completed"
        raw_result = call_operation("genomi.list_resources")
        job_path = background_jobs.jobs_dir() / f"{job_id}.json"
        background_jobs.write_job(
            job_path,
            {
                "job_id": job_id,
                "operation": "genomi.list_resources",
                "params": {},
                "params_digest": background_jobs.operation_params_digest("genomi.list_resources", {}),
                "status": "completed",
                "created_at": "2026-05-20T00:00:00+00:00",
                "started_at": "2026-05-20T00:00:00+00:00",
                "finished_at": "2026-05-20T00:00:01+00:00",
                "pid": 123,
                "result": raw_result,
            },
        )

        result = call_operation("genomi.check_background_job", {"job_id": job_id})

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["job_id"], job_id)
        self.assertEqual(set(result["operation_result"]), {"context_policy", "host_response_profiles", "local_runtime", "resource_groups", "toolset_disclosure"})
        self.assertIn("resource_groups", result["operation_result"])

        response = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "genomi.check_background_job", "arguments": {"job_id": job_id}},
            }
        )
        assert response is not None
        payload = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(set(payload["operation_result"]), {"context_policy", "host_response_profiles", "local_runtime", "resource_groups", "toolset_disclosure"})

    def test_background_job_reuses_active_same_operation_and_params(self) -> None:
        digest = background_jobs.operation_params_digest("genomi.list_resources", {})
        job_id = "runtime-list-resources-active"
        background_jobs.write_job(
            background_jobs.jobs_dir() / f"{job_id}.json",
            {
                "job_id": job_id,
                "operation": "genomi.list_resources",
                "params": {},
                "params_digest": digest,
                "status": "queued",
                "created_at": background_jobs.utc_now(),
            },
        )

        with mock.patch("genomi.runtime.background_jobs.subprocess.Popen") as popen:
            job = background_jobs.start_operation_job("genomi.list_resources", {})

        popen.assert_not_called()
        self.assertEqual(job["job_id"], job_id)
        self.assertTrue(job["reused_existing"])

    def _write_running_job(self, job_id: str, **overrides: object) -> Path:
        job_path = background_jobs.jobs_dir() / f"{job_id}.json"
        # A live pid (this process) so the pid probe alone never marks it dead;
        # the staleness path is what these tests exercise.
        job = {
            "job_id": job_id,
            "operation": "genomi.list_resources",
            "params": {},
            "params_digest": background_jobs.operation_params_digest("genomi.list_resources", {}),
            "status": "running",
            "pid": os.getpid(),
            "created_at": "2026-05-20T00:00:00+00:00",
            "started_at": background_jobs.utc_now(),
            "heartbeat_at": background_jobs.utc_now(),
        }
        job.update(overrides)
        background_jobs.write_job(job_path, job)
        return job_path

    def test_running_job_with_fresh_heartbeat_stays_active(self) -> None:
        job_path = self._write_running_job("hb-fresh")
        job = background_jobs.read_job(job_path=job_path)
        self.assertEqual(job["status"], "running")
        status = background_jobs.public_job_status(job)
        self.assertEqual(status["status"], "in_progress")
        self.assertIn("seconds_since_heartbeat", status)

    def test_live_worker_survives_stale_heartbeat_until_descriptor_closes(self) -> None:
        import subprocess
        import sys

        if background_jobs.fcntl is None:
            self.skipTest("POSIX file locks required")
        popen = subprocess.Popen

        def spawn(_cmd, **kwargs):
            # Stand in for a worker that cannot run its heartbeat thread.
            kwargs["stdin"] = subprocess.PIPE
            child = popen([sys.executable, "-c", "import sys; sys.stdin.read()"], **kwargs)
            self.addCleanup(child.wait, timeout=10)
            self.addCleanup(child.stdin.close)
            return child

        with mock.patch.object(subprocess, "Popen", side_effect=spawn):
            job = background_jobs.start_operation_job("genomi.list_resources", {})
        job_path = Path(job["job_path"])
        job["heartbeat_at"] = "2000-01-01T00:00:00+00:00"
        background_jobs.write_job(job_path, job)
        self.assertEqual(background_jobs.read_job(job_path=job_path)["status"], "running")
        reused = background_jobs.start_operation_job("genomi.list_resources", {})
        self.assertEqual(reused["job_id"], job["job_id"])
        self.assertTrue(reused["reused_existing"])

    def test_running_job_with_stale_heartbeat_is_marked_failed(self) -> None:
        # A zombie/defunct worker still answers os.kill(pid, 0); the stale
        # heartbeat is what flips it to failed instead of "running" forever.
        stale = "2026-05-20T00:00:00+00:00"
        job_path = self._write_running_job("hb-stale", heartbeat_at=stale, started_at=stale)
        job = background_jobs.read_job(job_path=job_path)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["error"]["code"], "background_job_stalled")
        # Persisted, so a second read sees the terminal status.
        self.assertEqual(background_jobs.read_job(job_path=job_path)["status"], "failed")

    def test_record_heartbeat_advances_running_job_and_skips_terminal(self) -> None:
        job_path = self._write_running_job("hb-advance", heartbeat_at="2026-05-20T00:00:00+00:00")
        background_jobs.record_heartbeat(job_path)
        bumped = background_jobs.read_job(job_path=job_path)
        self.assertNotEqual(bumped["heartbeat_at"], "2026-05-20T00:00:00+00:00")

        background_jobs.write_job(job_path, {**bumped, "status": "completed"})
        background_jobs.record_heartbeat(job_path)
        after = background_jobs.read_job(job_path=job_path)
        self.assertEqual(after["status"], "completed")

    def test_worker_termination_handler_records_failed_status(self) -> None:
        from genomi.runtime import job_worker

        job_path = self._write_running_job("signal-term")
        registered: dict[int, object] = {}
        def terminate(*args):
            handler = registered[job_worker.signal.SIGTERM]
            handler(int(job_worker.signal.SIGTERM), None)  # type: ignore[operator]

        with (
            mock.patch.object(job_worker.signal, "signal", side_effect=lambda sig, fn: registered.__setitem__(sig, fn)),
            mock.patch.object(job_worker, "call_operation", side_effect=terminate),
        ):
            self.assertEqual(job_worker.main(["--job", str(job_path)]), 1)

        job = background_jobs.read_job(job_path=job_path)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["error"]["code"], "background_job_signal")

    def test_forked_pool_child_signal_does_not_falsely_fail_the_job(self) -> None:
        # The handler is inherited by an operation's multiprocessing Pool
        # workers; when that Pool tears down (SIGTERM to workers, even on
        # success) a forked child must die quietly, not stamp the shared job
        # file failed while the real worker is still merging.
        from genomi.runtime import job_worker

        job_path = self._write_running_job("signal-child")
        registered: dict[int, object] = {}
        with (
            mock.patch("genomi.runtime.job_worker.signal.signal", side_effect=lambda sig, fn: registered.__setitem__(sig, fn)),
            mock.patch("genomi.runtime.job_worker.os.getpid", return_value=11111),
        ):
            job_worker._install_termination_handlers({})

        handler = registered[job_worker.signal.SIGTERM]
        sigterm = int(job_worker.signal.SIGTERM)
        with (
            mock.patch("genomi.runtime.job_worker.os.getpid", return_value=22222),  # a forked child
            mock.patch("genomi.runtime.job_worker.os._exit") as exit_mock,
        ):
            handler(sigterm, None)  # type: ignore[operator]

        exit_mock.assert_called_once_with(128 + sigterm)
        # Job left untouched — still running, not falsely failed.
        self.assertEqual(background_jobs.read_job(job_path=job_path)["status"], "running")
