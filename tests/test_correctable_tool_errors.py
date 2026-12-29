"""Tool errors must carry the facts a host needs to correct the call.

A host that receives only prose tends to invent a replacement value (a
placeholder path, a plausible library or operation name) and retry. These
tests assert that each such failure names real choices and that an unchanged
retry is reported as a repeat.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest import mock

from genomi.interfaces import mcp
from genomi.operations import OperationError, call_operation
from genomi.runtime import background_jobs, job_worker

from tests.support.runtime.genomi import GenomiRuntimeTestCase


def _tool_call(name: str, arguments: dict) -> dict:
    response = mcp.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    result = response["result"]
    return {"is_error": bool(result.get("isError")), "payload": json.loads(result["content"][0]["text"])}


class CorrectableToolErrorTests(GenomiRuntimeTestCase):
    def setUp(self) -> None:
        super().setUp()
        mcp._FAILED_CALL_COUNTS.clear()

    def test_missing_genome_source_lists_working_directory_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            working_directory = Path(tmp).resolve()
            (working_directory / "genome_export_v5.txt").write_text("# rsid\n", encoding="utf-8")
            (working_directory / "sample.vcf.gz").write_bytes(b"")
            (working_directory / "notes.md").write_text("not a genome\n", encoding="utf-8")
            with mock.patch.object(Path, "cwd", return_value=working_directory):
                with self.assertRaises(OperationError) as raised:
                    call_operation("genomi.parse_source", {"source": "/path/to/your/genome/data"})

        payload = raised.exception.to_json(operation="genomi.parse_source")
        self.assertEqual(payload["status"], "invalid_genome_source_path")
        self.assertEqual(payload["source"], "/path/to/your/genome/data")
        self.assertEqual(payload["source_state"], "does_not_exist")
        self.assertEqual(payload["searched_directory"], str(working_directory))
        self.assertEqual(
            payload["source_candidates"],
            [str(working_directory / "genome_export_v5.txt"), str(working_directory / "sample.vcf.gz")],
        )
        envelope = payload["evidence_envelope"]
        self.assertEqual(envelope["answer_readiness"], "cannot_answer_yet")
        self.assertIn("invalid_input:fix_params_before_retry", envelope["guidance"])
        self.assertEqual(
            [action["action"] for action in envelope["next_actions"]],
            ["confirm_candidate_with_user_then_parse", "ask_user_for_genome_source_path"],
        )

    def test_missing_genome_source_without_candidates_asks_the_user(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(Path, "cwd", return_value=Path(tmp)):
                with self.assertRaises(OperationError) as raised:
                    call_operation("genomi.parse_source", {"source": str(Path(tmp) / "absent.vcf")})

        payload = raised.exception.to_json(operation="genomi.parse_source")
        self.assertEqual(payload["source_candidates"], [])
        self.assertEqual(
            payload["evidence_envelope"]["next_actions"],
            [{"action": "ask_user_for_genome_source_path"}],
        )

    def test_directory_genome_source_lists_the_genome_files_inside_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            (folder / "genome_export_v5.txt").write_text("# rsid\n", encoding="utf-8")
            (folder / "archive.zip").mkdir()
            with self.assertRaises(OperationError) as raised:
                call_operation("genomi.parse_source", {"source": str(folder)})

        payload = raised.exception.to_json(operation="genomi.parse_source")
        self.assertEqual(payload["status"], "invalid_genome_source_path")
        self.assertEqual(payload["source_state"], "is_directory")
        self.assertEqual(payload["searched_directory"], str(folder))
        self.assertEqual(payload["source_candidates"], [str(folder / "genome_export_v5.txt")])

    def test_omitted_genome_source_lists_working_directory_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            working_directory = Path(tmp).resolve()
            (working_directory / "sample.vcf.gz").write_bytes(b"")
            with mock.patch.object(Path, "cwd", return_value=working_directory):
                with self.assertRaises(OperationError) as raised:
                    call_operation("genomi.parse_source", {})

        payload = raised.exception.to_json(operation="genomi.parse_source")
        self.assertEqual(payload["status"], "invalid_genome_source_path")
        self.assertEqual(payload["source_state"], "not_provided")
        self.assertEqual(payload["source_candidates"], [str(working_directory / "sample.vcf.gz")])
        self.assertEqual(
            [action["action"] for action in payload["evidence_envelope"]["next_actions"]],
            ["confirm_candidate_with_user_then_parse", "ask_user_for_genome_source_path"],
        )

    def test_unknown_library_lists_known_libraries(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation("genomi.check_libraries", {"libraries": ["pharmacogenomics", "gnomad"]})

        details = raised.exception.details
        self.assertEqual(raised.exception.code, "unknown_library")
        self.assertEqual(details["requested_libraries"], ["pharmacogenomics"])
        self.assertIn("pharmcat", details["closest_libraries"])
        self.assertIn("clinvar-grch38", details["known_libraries"])

    def test_unknown_operation_outside_any_namespace_suggests_close_names(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation("clinvars.scan_candidate", {})

        details = raised.exception.details
        self.assertEqual(raised.exception.code, "unknown_operation")
        self.assertIn("clinvar.scan_candidates", details["closest_operations"])
        self.assertIn("clinvar", details["operation_namespaces"])

    def test_dispatched_call_with_wrong_param_names_reports_the_accepted_params(self) -> None:
        outcome = _tool_call(
            "genomi.invoke",
            {"tool": "active_genome_index.classify_genotype_support", "params": {"rsid": "rs6025", "chrom": "1"}},
        )

        self.assertTrue(outcome["is_error"])
        payload = outcome["payload"]
        self.assertEqual(payload["status"], "invalid_params")
        self.assertEqual(payload["dispatched_tool"], "active_genome_index.classify_genotype_support")
        self.assertEqual(payload["unknown_params"], ["rsid"])
        self.assertEqual(payload["missing_required_params"], [])
        self.assertEqual(payload["accepted_params"]["pos"], {"type": "integer"})
        self.assertEqual(payload["accepted_params"]["min_depth"]["default"], 10)
        self.assertEqual(
            payload["evidence_envelope"]["next_actions"],
            [{"action": "complete_one_input_group", "alternatives": [["pos", "ref", "alt"], ["alleles"]]}],
        )

    def test_dispatched_call_reports_enum_choices_for_an_accepted_param(self) -> None:
        outcome = _tool_call("genomi.invoke", {"tool": "health_markers.scan_markers", "params": {"domains": ["apoe"]}})

        payload = outcome["payload"]
        self.assertEqual(payload["unknown_params"], ["domains"])
        self.assertEqual(payload["missing_required_params"], [])
        self.assertIn("venous_thrombosis", payload["accepted_params"]["domain_ids"]["items"]["enum"])

    def test_direct_call_with_a_wrong_param_name_reports_the_accepted_params(self) -> None:
        outcome = _tool_call("genomi.parse_source", {"path": "sample.vcf"})

        self.assertTrue(outcome["is_error"])
        payload = outcome["payload"]
        self.assertEqual(payload["status"], "invalid_params")
        self.assertEqual(payload["unknown_params"], ["path"])
        self.assertEqual(payload["accepted_params"]["source"]["type"], ["string", "object"])

    def test_error_message_is_reported_once_in_envelope_notes(self) -> None:
        payload = OperationError("needs_input", "gene is required").to_json(operation="variant.resolve")

        self.assertEqual(payload["evidence_envelope"]["notes"].count("gene is required"), 1)

    def test_repeating_an_identical_failed_call_is_reported_as_a_repeat(self) -> None:
        arguments = {"libraries": ["pharmacogenomics"]}

        first = _tool_call("genomi.check_libraries", arguments)
        second = _tool_call("genomi.check_libraries", dict(arguments))
        changed = _tool_call("genomi.check_libraries", {"libraries": ["pharmacogenomic"]})

        self.assertTrue(first["is_error"])
        self.assertNotIn("identical_failed_call_count", first["payload"])
        self.assertEqual(second["payload"]["identical_failed_call_count"], 2)
        self.assertEqual(
            second["payload"]["evidence_envelope"]["guidance"][0],
            "repeated_identical_failed_call:change_arguments_or_ask_user",
        )
        self.assertNotIn("identical_failed_call_count", changed["payload"])

    def test_a_call_that_later_succeeds_is_no_longer_counted_as_failing(self) -> None:
        arguments = {"libraries": ["gnomad"]}
        failure = OperationError("source_unavailable", "temporarily unavailable")
        with mock.patch.object(mcp, "_call_tool", side_effect=failure):
            _tool_call("genomi.check_libraries", arguments)
        succeeded = _tool_call("genomi.check_libraries", arguments)
        with mock.patch.object(mcp, "_call_tool", side_effect=failure):
            failed_again = _tool_call("genomi.check_libraries", arguments)

        self.assertFalse(succeeded["is_error"])
        self.assertNotIn("identical_failed_call_count", failed_again["payload"])

    def test_background_job_failure_keeps_error_details(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            job_path = Path(tmp) / "job.json"
            operation = "genomi.check_libraries"
            params = {"libraries": ["pharmacogenomics"]}
            job_path.write_text(
                json.dumps(
                    {
                        "job_id": "job-1",
                        "status": "queued",
                        "operation": operation,
                        "params": params,
                        "params_digest": background_jobs.operation_params_digest(operation, params),
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(job_worker, "_install_termination_handlers"):
                exit_code = job_worker.main(["--job", str(job_path)])
            job = json.loads(job_path.read_text(encoding="utf-8"))

        self.assertEqual(exit_code, 1)
        restored = OperationError.from_job_error(
            job["error"], default_code="background_job_failed", default_message="Background job failed."
        )
        self.assertEqual(restored.code, "unknown_library")
        self.assertIn("clinvar-grch38", restored.details["known_libraries"])
