"""Catalog-wide MCP checks and fixed synthetic evidence trajectories."""

import json
import os
from pathlib import Path
from unittest import mock

from jsonschema import Draft202012Validator

from genomi.active_genome_index import _agi_readiness, revisions
from genomi.evidence import envelope
from genomi.interfaces import mcp
from genomi.operations.registry.catalog_meta import (
    CAPABILITY_METADATA,
    EVIDENCE_PRODUCING_OPERATIONS,
)
from genomi.operations.registry.table import OPERATIONS, operation_discovery_payload
from tests import test_personal_research as personal
from tests.support.matrix.capability_contract import (
    MatrixCaseContext,
    PUBLIC_DETERMINISTIC_OPERATION_CASES,
)
from tests.test_rare_variants import RareVariantTestCase


def _size(payload):
    return len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())


class ToolingEvals(RareVariantTestCase):
    def setUp(self):
        super().setUp()
        self.costs = []
        discovery = operation_discovery_payload()
        self.defaults = {tool["name"] for tool in discovery["tools"]}
        self.direct = self.defaults | {
            tool["name"]
            for capability, entry in discovery["capability_index"].items()
            if entry.get("direct_only")
            for tool in operation_discovery_payload(capability=capability)["tools"]
        }
        self.context = MatrixCaseContext(Path.cwd())

    prepare = personal.PersonalResearchTests.prepare

    def tool(self, name, *, error=False, **params):
        direct = name in self.direct
        response = mcp.handle_request(
            {
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": name if direct else "genomi.invoke",
                    "arguments": params if direct else {"tool": name, "params": params},
                },
            }
        )["result"]
        message = response["content"][0]["text"]
        self.assertEqual(bool(response.get("isError")), error, message[:1500])
        self.costs.append((name, len(message.encode())))
        result = json.loads(message)
        if not direct:
            self.assertEqual(result["dispatched_tool"], name)
        return result

    def test_focused_guidance_and_full_contracts_fit_the_context_budget(self):
        total = 0
        definitions = {op.name: op.tool_definition() for op in OPERATIONS}
        for operation in OPERATIONS:
            Draft202012Validator.check_schema(operation.input_schema)
        for capability in CAPABILITY_METADATA:
            with self.subTest(capability=capability):
                payload = mcp.handle_request(
                    {
                        "id": 1,
                        "method": "tools/list",
                        "params": {"capability": capability},
                    }
                )["result"]
                context = payload["skill_context"]
                expected = {
                    name: tool
                    for name, tool in definitions.items()
                    if tool["annotations"]["toolCapability"] == capability
                }
                self.assertEqual({t["name"]: t for t in payload["tools"]}, expected)
                self.assertEqual(
                    context["default_complete"], set(expected) <= self.defaults
                )
                self.assertTrue(context["documents"])
                for doc in context["documents"]:
                    self.assertEqual(doc["status"], "available")
                    self.assertTrue(doc["content"].strip())
                total += _size(payload)
        print("Discovery bytes", _size(operation_discovery_payload()), total)
        self.assertLess(total, 500_000)

    def test_every_operation_rejects_invalid_arguments_before_work(self):
        with (
            mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1"),
            mock.patch.object(mcp.background_jobs, "start_operation_job") as start,
        ):
            for operation in OPERATIONS:
                with self.subTest(operation=operation.name):
                    result = self.tool(
                        operation.name, error=True, unrecognized_field="synthetic"
                    )
                    self.assertEqual(result["error"], "invalid_params")
                    self.assertEqual(result["unknown_params"], ["unrecognized_field"])
                    self.assertEqual(
                        set(result["accepted_params"]),
                        set(operation.input_schema["properties"]),
                    )
                    self.assertFalse(
                        result["evidence_envelope"]["negative_inference"]["allowed"]
                    )
            bad = self.tool("variant.resolve", error=True, chrom="2", pos="synthetic")
            self.assertEqual(bad["validation_errors"][0]["path"], ["pos"])
            missing = self.tool("variant.resolve", error=True, chrom="2")
            self.assertIn(
                ["chrom", "pos"], missing["validation_errors"][0]["alternatives"]
            )
            start.assert_not_called()

    def test_public_matrix_round_trips_through_the_declared_host_contract(self):
        for case in PUBLIC_DETERMINISTIC_OPERATION_CASES:
            with self.subTest(name=case.operation):
                result = self.tool(case.operation, **case.params(self.context))
                if case.operation in EVIDENCE_PRODUCING_OPERATIONS:
                    env = result["evidence_envelope"]
                    self.assertEqual(env["operation"], case.operation)
                    self.assertEqual(result["headline"], env["headline"])
                    self.assertFalse(env["negative_inference"]["allowed"])
        print("Public matrix", self.costs)

    def test_planning_without_support_is_not_a_finding(self):
        packet = self.tool(
            "research.build_target_packet", target_type="gene", gene="TEST1"
        )
        self.assertLess(self.costs[-1][1], 14_000)
        env = packet["evidence_envelope"]
        self.assertEqual(env["observations"]["stored_research_count"], 0)
        self.assertEqual(env["coverage"]["consulted_sources"], ["stored_research"])
        self.assertEqual(env["finding_state"], "not_observed_in_consulted_scope")
        self.assertTrue(packet["source_catalog"]["sources"][0]["source_id"])
        risk = self.tool(
            "phenotype.plan_risk_investigation",
            gene="TEST1",
            search_stored_research=False,
        )
        self.assertEqual(
            risk["evidence_envelope"]["answer_readiness"], "cannot_answer_yet"
        )
        self.assertTrue(risk["evidence_envelope"]["next_actions"])

    def test_empty_refused_and_failed_scopes_outrank_incidental_counts(self):
        for status, state in (
            ("out_of_scope_for_input", "not_assessed"),
            ("in_scope_empty", "not_observed_in_consulted_scope"),
            ("retrieval_failed", "not_assessed"),
            ("active_genome_index_incomplete", "not_assessed"),
        ):
            result = envelope.derive_default_envelope(
                "research.search",
                {
                    "query": "synthetic",
                    "coverage_state": status,
                    "status": status,
                    "count": 2,
                },
            )
            self.assertEqual(result["finding_state"], state)
            self.assertFalse(result["negative_inference"]["allowed"])

    def test_table_retains_only_row_evidence_and_limits_after_filtering(self):
        operation = "functional_genomics.import_perturbation_table"
        params = next(
            c for c in PUBLIC_DETERMINISTIC_OPERATION_CASES if c.operation == operation
        ).params(self.context)
        params.update(
            genes=["TEST1"],
            limit=1,
            source_title="Synthetic table",
            cell_line="QUERY_ONLY",
        )
        params["table"] = self.context.write_text(
            "test.tsv", "symbol\tscore\nOTHER\t1\nTEST1\t2\nTEST1\t3\n"
        )
        result = self.tool(operation, **params)
        self.assertEqual(result["table"]["matching_row_count"], 2)
        self.assertEqual(result["table"]["truncated_row_count"], 1)
        (row,) = result["source_records"]
        self.assertEqual(row["table_row"], 2)
        self.assertEqual(row["verified_fields"], {"genes": ["TEST1"]})
        self.assertFalse(row["verification"]["direct_perturbation_support"])
        self.assertEqual(result["verified_source_record_ids"], [row["record_id"]])

    def test_large_table_keeps_every_source_and_verified_membership(self):
        operation = "functional_genomics.import_perturbation_table"
        params = next(
            c for c in PUBLIC_DETERMINISTIC_OPERATION_CASES if c.operation == operation
        ).params(self.context)
        params["table"] = self.context.write_text(
            "screen100.tsv",
            "symbol\tcell line\ttreatment\treadout\tscore\n"
            + "".join(f"EGFR\tA549\tDMSO\tresistance\t{i}\n" for i in range(100)),
        )
        result = self.tool(operation, **params)
        rows = result["source_records"]
        self.assertEqual(len(rows), 100)
        self.assertEqual(
            result["direct_perturbation_source_record_ids"],
            [row["record_id"] for row in rows],
        )
        self.assertTrue(all(row["finding"] and row["support_spans"] for row in rows))
        print("Table", self.costs)
        self.assertLess(self.costs[-1][1], 260_000)

    def test_build_conflicts_are_actionable_across_personal_reads(self):
        self.prepare(count=3)
        for name, params in (
            ("variant.resolve", {"region": "2:1000-1005"}),
            (
                "active_genome_index.classify_genotype_support",
                dict(chrom="2", pos=1000, ref="A", alt="G"),
            ),
            (
                "active_genome_index.classify_region_callability",
                {"region": "2:1000-1005"},
            ),
            ("active_genome_index.classify_callset_qc", {}),
            ("clinvar.match_variants", {}),
            ("clinvar.scan_candidates", {}),
        ):
            with self.subTest(name=name):
                result = self.tool(name, genome_build="GRCh38", error=True, **params)
                self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
                self.assertEqual(result["agi_genome_build"], "GRCh37")
                self.assertEqual(
                    result["evidence_envelope"]["next_actions"][0]["genome_build"],
                    "GRCh37",
                )
        public = self.tool(
            "variant.resolve",
            rsid="rs1234",
            genome_build="GRCh38",
            include_active_genome_index=False,
        )
        self.assertEqual(public["sample_context"]["count"], 0)
        public = self.tool(
            "variant.resolve", rsid="rs1234", include_active_genome_index=False
        )
        defaults = {d["parameter"]: d["value"] for d in public["defaults_applied"]}
        self.assertEqual(defaults["genome_build"], "GRCh38")

    def test_unchanged_index_digest_reused_until_revocation(self):
        self.prepare(count=10)
        with (
            mock.patch.object(
                _agi_readiness,
                "_active_genome_index_readiness_from_connection",
                wraps=_agi_readiness._active_genome_index_readiness_from_connection,
            ) as reads,
            mock.patch.object(
                revisions,
                "compute_agi_artifact_sha256",
                wraps=revisions.compute_agi_artifact_sha256,
            ) as hashes,
        ):
            for n, name in enumerate(
                ("health_markers.review_genome", "health_markers.scan_markers"), 1
            ):
                self.assertEqual(self.tool(name)["coverage_state"], "data_returned")
                self.assertEqual(hashes.call_count, 1)
                self.assertLessEqual(reads.call_count, 2 * n)
            self.tool("active_genome_index.revoke_access")
            reads.reset_mock()
            result = self.tool(
                "health_markers.relate_measurements",
                measurements=[
                    {
                        "analyte": "vitamin_d",
                        "date": "2024-05-02",
                        "value": 30,
                        "unit": "ng/mL",
                    }
                ],
            )
            self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
            reads.assert_not_called()

    def test_region_keeps_calls_and_provenance(self):
        self.prepare()
        result = self.tool("variant.resolve", region="2:1000-1150", limit=150)
        rows = result["sample_context"]["matches"]
        self.assertEqual(len(rows), 150)
        self.assertTrue(
            all(
                row["agi_id"] and row["genotype"] == "0/1" and row["depth"] == 40
                for row in rows
            )
        )
        print("Region", self.costs)
        self.assertLess(self.costs[-1][1], 95_000)

    def test_personal_and_public_medication_defaults_follow_session_scope(self):
        from tests.test_active_genome_index_sequencing_e2e import (
            ActiveGenomeIndexSequencingE2ETests,
        )

        self.prepare(count=5)
        fixtures = ActiveGenomeIndexSequencingE2ETests()
        with (
            fixtures._mock_native_pgx_sources(),
            mock.patch.object(
                revisions,
                "compute_agi_artifact_sha256",
                wraps=revisions.compute_agi_artifact_sha256,
            ) as hashes,
            mock.patch.object(
                _agi_readiness,
                "_active_genome_index_readiness_from_connection",
                wraps=_agi_readiness._active_genome_index_readiness_from_connection,
            ) as reads,
        ):
            for name, params in (
                (
                    "decode.build_dashboard_evidence",
                    {
                        "panels": ["overview", "variants", "nutrigenomics", "ancestry"],
                        "nutrigenomics_domain_ids": ["folate_metabolism"],
                    },
                ),
                (
                    "pharmacogenomics.review_medication",
                    {
                        "drug": "nativedrug",
                        "gene": "CYP2C19",
                        "rsid": "rs4244285",
                    },
                ),
            ):
                result = self.tool(name, **params)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(hashes.call_count, 1)
                print(name, "readiness", reads.call_count, "digests", hashes.call_count)
                reads.reset_mock()
            hashes.reset_mock()
            defaults = {d["parameter"]: d["value"] for d in result["defaults_applied"]}
            self.assertEqual(defaults["genome_build"], "GRCh37")
            self.assertTrue(defaults["include_active_genome_index"])
            self.tool("active_genome_index.revoke_access")
            result = self.tool(
                "pharmacogenomics.review_medication",
                drug="nativedrug",
                rsid="rs4244285",
            )
            defaults = {d["parameter"]: d["value"] for d in result["defaults_applied"]}
            self.assertEqual(defaults["genome_build"], "GRCh38")
            self.assertFalse(defaults["include_active_genome_index"])
            reads.assert_not_called()
            hashes.assert_not_called()

    def test_attestation_expires_when_the_index_is_replaced(self):
        from genomi.active_genome_index import read_scope

        path = Path("synthetic-index")
        path.write_bytes(b"original")
        with read_scope.agi_read_scope():
            identity = {"agi_artifact_sha256": "digest", "agi_snapshot_id": "snapshot"}
            read_scope.remember(
                path, read_scope.fingerprint(path), identity, {"complete": True}
            )
            self.assertEqual(
                read_scope.verified_identity(path, "digest", "snapshot"), identity
            )
            self.assertIsNone(
                read_scope.verified_identity(path, "different", "snapshot")
            )
            self.assertIsNone(read_scope.verified_identity(path, "digest", "different"))
            path.write_bytes(b"replacement")
            with self.assertRaises(revisions.ActiveGenomeIndexArtifactIntegrityError):
                read_scope.completed_readiness(path)
            with self.assertRaises(revisions.ActiveGenomeIndexArtifactIntegrityError):
                read_scope.verified_identity(path, "digest", "snapshot")

    def test_completed_job_is_bound_to_session_and_genome_approval(self):
        jobs = mcp.background_jobs
        self.prepare(count=5)
        operation = "variant.resolve"
        params = {"rsid": "rs1234"}
        job_id = "synthetic-variant-review"
        jobs.write_job(
            jobs.jobs_dir() / f"{job_id}.json",
            {
                "operation": operation,
                "job_id": job_id,
                "status": "completed",
                "params": params,
                "params_digest": jobs.operation_params_digest(operation, params),
                "result": {"status": "completed", "sample_context": {"count": 1}},
            },
        )
        check = "genomi.check_background_job"
        self.assertEqual(
            self.tool(check, job_id=job_id)["operation_result"]["sample_context"][
                "count"
            ],
            1,
        )
        with mock.patch.dict(os.environ, GENOMI_SESSION_ID="different-session"):
            self.assertEqual(
                self.tool(check, error=True, job_id=job_id)["error"],
                "background_job_context_changed",
            )
        self.tool("active_genome_index.revoke_access")
        failure = self.tool(check, error=True, job_id=job_id)
        self.assertEqual(failure["error"], "background_job_context_changed")
        envelope = failure["evidence_envelope"]
        self.assertEqual(envelope["next_actions"][0]["operation"], "genomi.describe_context")
        self.assertIn(
            "background_job_context_changed:verify_session_and_genome_before_retry",
            envelope["guidance"],
        )

    def test_dispatched_job_tracks_the_capability_and_contextual_defaults(self):
        self.prepare(count=3)
        name = "variant.resolve"
        job = {"operation": name, "job_id": "pending-variant", "status": "running"}
        with (
            mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1"),
            mock.patch.object(
                mcp.background_jobs, "start_operation_job", return_value=job
            ) as start,
            mock.patch.object(mcp.background_jobs, "wait_for_job", return_value=job),
        ):
            pending = self.tool(name, rsid="rs1234")
        start.assert_called_once_with(name, {"rsid": "rs1234"})
        self.assertEqual(pending["evidence_envelope"]["operation"], name)
        self.assertEqual(pending["check"]["params"], {"job_id": "pending-variant"})
        defaults = {d["parameter"]: d["value"] for d in pending["defaults_applied"]}
        self.assertTrue(defaults["include_active_genome_index"])
        self.assertEqual(defaults["genome_build"], "GRCh37")
