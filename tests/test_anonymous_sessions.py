from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from unittest import mock

from genomi.interfaces.mcp import handle_request
from genomi.operations import OperationError, call_operation
from genomi.runtime import background_jobs, context

from tests.support.runtime.genomi import GenomiRuntimeTestCase


class AnonymousSessionTests(GenomiRuntimeTestCase):
    def setUp(self) -> None:
        super().setUp()
        source = Path(__file__).resolve().parents[1] / "src"
        patch = mock.patch.dict(
            os.environ,
            PYTHONPATH=os.pathsep.join((str(source), os.getenv("PYTHONPATH", ""))),
            OPENHARNESS_DATA_DIR=str(self.genomi_home / "shared-data"),
            OPENHARNESS_CONFIG_DIR=str(self.genomi_home / "shared-config"),
        )
        patch.start()
        self.addCleanup(patch.stop)

    def initialize(self) -> None:
        response = handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "host"}}},
            transport="stdio",
        )
        self.assertEqual(response["result"]["serverInfo"]["name"], "genomi")

    def prepare_genome(self) -> str:
        vcf = Path(self._home_tmp.name) / "synthetic.vcf"
        vcf.write_text(
            "##fileformat=VCFv4.2\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            "1\t100\trs1\tA\tG\t.\tPASS\t.\tGT\t0/1\n",
            encoding="utf-8",
        )
        result = call_operation("genomi.parse_source", {"source": str(vcf), "set_default_user": True})
        agi_id = result["active_genome_index"]["agi_id"]
        self.assertTrue(context.agi_access_approved(agi_id))
        return agi_id

    def test_anonymous_approval_reaches_own_worker_and_expires_on_reinitialize(self) -> None:
        self.initialize()
        agi_id = self.prepare_genome()
        job = background_jobs.start_operation_job("active_genome_index.summarize", {})
        completed = background_jobs.wait_for_job(job["job_id"], timeout_seconds=30)
        self.assertEqual(completed["status"], "completed")
        self.assertIn("outputs", completed["result"])

        self.initialize()
        metadata = call_operation("genomi.describe_context")
        self.assertEqual(metadata["active_agi_id"], agi_id)
        self.assertFalse(metadata["active_genome_index_access"]["approved"])
        with self.assertRaises(OperationError) as denied:
            call_operation("active_genome_index.summarize")
        self.assertEqual(denied.exception.code, "active_genome_index_approval_required")
        with self.assertRaises(OperationError) as changed:
            background_jobs.wait_for_job(job["job_id"], timeout_seconds=0)
        self.assertEqual(changed.exception.code, "background_job_context_changed")

    def test_new_process_in_same_directory_needs_its_own_approval(self) -> None:
        self.prepare_genome()
        result = subprocess.check_output(
            [
                sys.executable, "-c",
                "from genomi.runtime import context; print(context.agi_access_approved())",
            ],
            text=True,
        )
        self.assertEqual(result.strip(), "False")
        self.assertTrue(context.agi_access_approved())

    def test_explicit_chat_survives_reconnect_and_changes_with_thread_id(self) -> None:
        with mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID="chat-1"):
            self.initialize()
            agi_id = self.prepare_genome()
            self.initialize()
            self.assertTrue(context.agi_access_approved(agi_id))
        with mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID="chat-2"):
            self.assertFalse(context.agi_access_approved(agi_id))
