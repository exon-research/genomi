"""Public intake contract for grouped genomic files, including detached workers."""

import json
import os
from pathlib import Path
from unittest import mock

from genomi.active_genome_index import source_intake
from genomi.interfaces.mcp import handle_request
from genomi.operations import call_operation, get_operation
from genomi.operations.registry import handlers_admin
from genomi.operations.registry.validation import require_params_in_input_schema
from genomi.runtime import background_jobs, context
from tests.support.runtime.genomi import GenomiRuntimeTestCase


def parse(source, **options):
    response = handle_request({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "genomi.parse_source", "arguments": {"source": source, **options}},
    })
    return json.loads(response["result"]["content"][0]["text"])


class MultiSourceOperationTests(GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.group = {"members": [
            {"path": "~/private-alpha.vcf", "role": "small_calls"},
            {"path": "~/private-beta.cram", "role": "alignment"},
        ]}

    def test_public_schema_for_paths_roles_and_fastq_pairs(self):
        schema = get_operation("genomi.parse_source").tool_definition()["inputSchema"]["properties"]["source"]
        self.assertEqual(schema["properties"]["confirm_same_sample"]["default"], False)
        for source in ("sample.cram", self.group, {"members": [
            {"path": "sample_R1.fq", "role": "reads_1", "pair": "lane1"},
            {"path": "sample_R2.fq", "role": "reads_2", "pair": "lane1"},
        ]}):
            require_params_in_input_schema("genomi.parse_source", {"source": source})

    def test_bad_member_fails_validation_before_worker_start(self):
        first = self.group["members"][0]
        with mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1"), mock.patch.object(
            background_jobs, "start_operation_job"
        ) as start:
            for group, constraint in [
                ({"members": [first]}, "minItems"),
                ({"members": [first, first]}, "uniqueItems"),
                ({"members": [first, {"path": " "}]}, "pattern"),
                ({"members": [first, {"path": "b.vcf", "role": "unknown"}]}, "enum"),
                ({"members": [first, {"path": "b.vcf", "sample": "private"}]}, "additionalProperties"),
                ({**self.group, "confirm_same_sample": "yes"}, "type"),
            ]:
                with self.subTest(group=group):
                    response = parse(group)
                    self.assertEqual(response["error"], "invalid_params")
                    self.assertEqual(response["validation_errors"][0]["constraint"], constraint)
            start.assert_not_called()

    def test_blocked_intake_has_no_registration_or_session_grant(self):
        before = context.describe_context()
        with mock.patch.object(source_intake, "parse_source", return_value={
            "status": "blocked", "source_format": "multi", "reason": "sample_identity_unverified",
            "source": "private-manifest.json", "member_index": 1,
            "next_actions": [{"action": "confirm_same_sample"}],
        }) as intake:
            result = parse(self.group)
        self.assertEqual(intake.call_args.args[0], self.group)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "sample_identity_unverified")
        self.assertEqual(result["member_index"], 1)
        self.assertEqual(result["next_actions"], [{"action": "confirm_same_sample"}])
        defaults = {item["parameter"]: item["value"] for item in result["defaults_applied"]}
        self.assertEqual(defaults["source.confirm_same_sample"], False)
        after = context.describe_context()
        for key in ("active_agi_id", "active_genome_index_registry", "active_genome_index_access"):
            self.assertEqual(after[key], before[key])

    def test_private_exception_text_stays_local(self):
        for error, expected in [
            (ValueError("sample_identity_mismatch"), "sample_identity_mismatch"),
            (ValueError("wrong sample PRIVATE_SAMPLE"), "multi_source_intake_failed"),
            (OSError("/private/case.cram"), "multi_source_intake_failed"),
        ]:
            with self.subTest(error=error), mock.patch.object(source_intake, "parse_source", side_effect=error):
                result = parse(self.group)
                self.assertEqual(result["error"], "invalid_genome_source_group")
                self.assertEqual(result["reason"], expected)
                self.assertEqual(result["message"], "Unable to import the genome files.")

    def test_identical_pending_request_is_reused_in_this_session(self):
        with (
            mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1", GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS="0"),
            mock.patch.object(background_jobs.subprocess, "Popen", return_value=mock.Mock(pid=os.getpid())) as launch,
            mock.patch.object(background_jobs, "_reap_detached_process"),
        ):
            pending = parse(self.group)
            reused = parse(self.group)
        self.assertEqual(pending["status"], "in_progress")
        self.assertEqual(reused["job_id"], pending["job_id"])
        self.assertTrue(reused["reused_existing"])
        self.assertEqual(reused["check"]["params"], {"job_id": pending["job_id"]})
        launch.assert_called_once()

    def test_stale_rebuild_uses_registered_group_and_original_owner(self):
        folder = Path(self._home_tmp.name)
        manifest = folder / "private.json"
        manifest.touch()
        index = folder / "agi.sqlite"
        index.touch()
        record = {
            "agi_intake_source_path": str(manifest), "agi_path": str(index), "agi_source_format": "multi",
            "genome_build": "GRCh38",
        }
        registry = {
            "agis": {"agi1": record},
            "users": {"U": {"nickname": "Synthetic", "agi_ids": ["agi1"]}},
        }
        with (
            mock.patch.object(context, "load_registry", return_value=registry),
            mock.patch.object(handlers_admin, "_stored_agi_schema", return_value=1),
            mock.patch.object(handlers_admin, "_effective_runtime_schema", return_value=2),
            mock.patch.object(source_intake, "load_multi_source", return_value=self.group) as load,
            mock.patch.object(background_jobs, "start_operation_job", return_value={"job_id": "job1"}) as start,
        ):
            outcome = handlers_admin._reparse_stale_genomes()
            self.assertEqual(outcome["launched"][0]["job_id"], "job1")
            registry["users"]["V"] = {"nickname": "Other", "agi_ids": ["agi1"]}
            self.assertEqual(handlers_admin._reparse_stale_genomes()["skipped"][0]["reason"], "multi_source_owner_unresolved")
        load.assert_called_once_with(manifest)
        start.assert_called_once_with("genomi.parse_source", {
            "source": self.group, "user_nickname": "Synthetic", "genome_build": "GRCh38", "force": True,
        })

    def test_background_vcfs_publish_one_private_index_and_scoped_access(self):
        members = []
        for pos in (100, 200):
            path = Path(self._home_tmp.name) / f"private-{pos}.vcf"
            path.write_text(
                "##fileformat=VCFv4.2\n##reference=GRCh38\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tPRIVATE_SAMPLE\n"
                f"1\t{pos}\t.\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:30:99\n",
                encoding="utf-8",
            )
            members.append({"path": str(path), "role": "small_calls"})
        group = {"members": members, "confirm_same_sample": True}
        with mock.patch.dict(
            os.environ, GENOMI_MCP_BACKGROUND="1", GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS="0",
            PYTHONPATH=os.pathsep.join((str(Path(__file__).resolve().parents[1] / "src"), os.getenv("PYTHONPATH", ""))),
        ):
            queued = parse(group, genome_build="GRCh38", user_nickname="Synthetic")
            self.assertEqual(queued["status"], "in_progress")
            job = background_jobs.wait_for_job(queued["job_id"], timeout_seconds=60)
            self.assertEqual(job["status"], "completed", job.get("error"))
            result = call_operation("genomi.check_background_job", queued["check"]["params"])["operation_result"]
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["source_format"], "multi")
        self.assertEqual([item["role"] for item in result["members"]], ["small_calls", "small_calls"])
        self.assertTrue(result["identity_check"])
        self.assertTrue(result["active_genome_index_access"]["approved"])
        self.assertTrue(all(secret not in json.dumps(result) for secret in (
            "PRIVATE_SAMPLE", "private-100.vcf", "private-200.vcf", self._home_tmp.name,
        )))
        selected = context.describe_context()
        self.assertEqual(selected["active_genome_index_registry"]["known_agi_count"], 1)
        self.assertEqual(selected["active_user"]["nickname"], "Synthetic")
        self.assertEqual(selected["active_agi_id"], result["active_genome_index"]["agi_id"])
