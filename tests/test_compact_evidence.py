"""End-to-end MCP evidence projections using only synthetic data."""

import json
import os
from unittest.mock import patch

from genomi.interfaces.evidence_view import job_evidence_view
from genomi.runtime import background_jobs, context
from tests.support.personal_research import write_case
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


def _unpack(value):
    if isinstance(value, list):
        return [_unpack(item) for item in value]
    if isinstance(value, dict):
        if set(value) == {"columns", "rows"}:
            return [
                dict(zip(value["columns"], row, strict=True)) for row in value["rows"]
            ]
        return {k: _unpack(v) for k, v in value.items()}
    return value


class CompactEvidenceTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        source = self.genomi_home / "synthetic.vcf"
        write_case(source, self.genomi_home)
        self.tool("genomi.parse_source", source=str(source), genome_build="GRCh37")

    def _compact(self, name, timeout="30"):
        with patch.dict(
            os.environ,
            GENOMI_MCP_BACKGROUND="1",
            GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS=timeout,
        ):
            return self.tool("genomi.invoke", tool=name, params={}, view="compact")

    def test_all_candidate_groups_round_trip_and_replay_requires_approval(self):
        scan = self._compact("clinvar.scan_candidates")
        trace = scan.pop("full_trace")
        full = self.tool(trace["operation"], **trace["params"])["operation_result"]
        self.assertEqual(scan["dispatched_tool"], "clinvar.scan_candidates")
        self.assertEqual(
            _unpack(scan), dict(full, dispatched_tool=scan["dispatched_tool"])
        )
        groups = {g["group"]: g for g in scan["candidates_by_evidence_group"]}
        conflict = groups["clinvar_conflicting"]
        self.assertEqual(conflict["selected"], 51)
        self.assertEqual(len(conflict["candidates"]["rows"]), conflict["emitted"])
        self.assertIn("clinical_significance", conflict["candidates"]["columns"])
        self.assertLess(self.costs[1][1], len(json.dumps(full, separators=(",", ":"))))
        self.assertFalse(scan["evidence_envelope"]["negative_inference"]["allowed"])
        with patch.dict(os.environ, GENOMI_SESSION_ID="a-different-session"):
            denied = self.tool(trace["operation"], error=True, **trace["params"])
            self.assertEqual(denied["error"], "background_job_context_changed")
        context.revoke_agi_access()
        denied = self.tool(trace["operation"], error=True, **trace["params"])
        self.assertEqual(denied["error"], "background_job_context_changed")

    def test_timeout_continuation_and_changed_trace(self):
        pending = self._compact("health_markers.review_genome", timeout="0")
        self.assertEqual(pending["status"], "in_progress")
        check = pending["check"]
        self.assertEqual(check["params"]["view"], "compact")
        with patch.dict(os.environ, GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS="30"):
            result = self.tool(check["operation"], **check["params"])[
                "operation_result"
            ]
        trace = result.pop("full_trace")
        full = self.tool(trace["operation"], **trace["params"])["operation_result"]
        self.assertEqual(_unpack(result), full)
        self.assertEqual(
            full["haplotype_calls"][0]["assumption"], "rare_e1_haplotype_absent"
        )
        job_id = trace["params"]["job_id"]
        path = background_jobs.resolve_job_path(job_id=job_id)
        job = background_jobs.read_job(job_id=job_id)
        job["result"]["status"] = "changed"
        background_jobs.write_job(path, job)
        error = self.tool(trace["operation"], error=True, **trace["params"])
        self.assertEqual(error["error"], "evidence_trace_changed")

    def test_small_inline_and_irregular_records_keep_full_shape(self):
        short = self.tool(
            "genomi.invoke",
            tool="sequence.translate",
            params={"sequence": "ATG"},
            view="compact",
        )
        self.assertEqual(short["translation"]["amino_acids"], "M")
        rows = [{"pos": 1, "frequency": None}, {"pos": 2}]
        full = {"evidence_envelope": {"observations": rows}, "variants": rows}
        job = {"job_id": "example", "operation": "variant.resolve"}
        self.assertEqual(job_evidence_view(job, full, compact=True), full)
        invalid = self.tool(
            "genomi.invoke",
            tool="clinvar.scan_candidates",
            params={},
            view="brief",
            error=True,
        )
        self.assertEqual(invalid["error"], "invalid_params")
