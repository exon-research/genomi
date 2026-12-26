"""Public plans and packets use only reusable research, even in a mixed store."""

import json

from genomi.evidence import query_research_findings
from genomi.interfaces import mcp
from genomi.runtime import context
from tests import test_evidence_updates as fx
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_multi_intake import vcf

RISK = "phenotype.plan_risk_investigation"
PACKET = "research.build_target_packet"
GENE = {"target_type": "gene", "gene": "GENEA"}


class PublicResearchScopeTests(McpTrajectoryMixin, fx.EvidenceUpdateTestCase):
    def research(self, name, *, error=False, **params):
        response = mcp.handle_request({
            "id": 1, "method": "tools/call", "params": {"name": name, "arguments": params},
        })["result"]
        text = response["content"][0]["text"]
        self.assertEqual(bool(response.get("isError")), error, text[:500])
        return json.loads(text)

    def mixed_store(self, db):
        for scope, date, text in (
            ("shared", "2026-01-01", "Public amberstone"),
            ("private", "2026-03-01", "Personal violetstone"),
        ):
            result = self.research("research.record", db=db, scope=scope, sync_shared=False, payload={
                "target": {"type": "gene", "gene": "GENEA"},
                "source": {"title": "Synthetic", "url": "https://example.test/" + scope, "accessed_at": date},
                "finding": {"text": text},
            })
            self.assertEqual(result["inserted_findings"], 1)

    def check_counts(self, result, count):
        self.assertEqual(result["stored_research_summary"]["record_count"], count)
        self.assertEqual(result["gene_context_summary"]["reviewed_research_count"], count)

    def test_private_only_store_yields_empty_public_evidence(self):
        db = str(self.genomi_home / "personal.sqlite")
        targets = {"gene": "GENEA", "condition": "Cobalt", "topic": "Granite"}
        recorded = self.research("research.record", db=db, scope="private", sync_shared=False, payload=[
            {
                "target": {"type": kind, kind: value},
                "source": {"title": "Synthetic", "url": "https://example.test/" + kind},
                "finding": {"text": "Personal note about " + value},
            }
            for kind, value in targets.items()
        ])
        self.assertEqual(recorded["inserted_findings"], 3)
        plan = self.tool(RISK, db=db, **targets)
        self.assertEqual(plan["stored_research_summary"]["exact_target_count"], 3)
        self.check_counts(plan, 0)
        self.assertEqual(plan["evidence_envelope"]["answer_readiness"], "cannot_answer_yet")
        for kind, value in targets.items():
            packet = self.research(PACKET, db=db, target_type=kind, **{kind: value})
            self.assertEqual(packet["stored_research"]["records"], [])
            self.assertEqual(packet["stored_research"]["freshness"]["status"], "no_reviewed_sources")
            self.assertEqual(packet["evidence_envelope"]["finding_state"], "not_observed_in_consulted_scope")

    def test_standalone_scope_precedes_limits_search_and_summary(self):
        db = str(self.genomi_home / "mixed.sqlite")
        self.mixed_store(db)
        history = query_research_findings(db, **GENE)
        self.assertEqual([row["scope"] for row in history["records"]], ["private", "shared"])
        private = self.research("research.query", db=db, scope="private", **GENE)
        self.assertEqual(private["records"][0]["finding"]["text"], "Personal violetstone")

        for limit in (1, 20):
            plan = self.tool(RISK, db=db, gene="GENEA", limit=limit)
            self.assertEqual(plan["context_scope"], "public_only")
            self.check_counts(plan, 1)
            packet = self.research(PACKET, db=db, **GENE, limit=limit)
            stored = packet["stored_research"]
            self.assertEqual(stored["records"], [history["records"][1]])
            self.assertEqual(stored["freshness"]["latest_source_accessed_at"], "2026-01-01")
            self.assertEqual(packet["evidence_envelope"]["observations"]["stored_research_count"], 1)
            actions = {item["tool"]: item["params"] for item in packet["available_operations"]}
            for tool in ("research.query", "research.search"):
                self.assertEqual(actions[tool]["scope"], "shared")
        for term, count in (("violetstone", 0), ("amberstone", 1)):
            plan = self.tool(RISK, db=db, topic=term, limit=1)
            self.assertEqual(plan["stored_research_summary"]["search_count"], 1)
            self.assertEqual(plan["stored_research_summary"]["record_count"], count)

    def test_private_matches_require_the_approved_store(self):
        self.install_earlier_release()
        self.tool("genomi.parse_source", source=str(fx.GENOME))
        self.tool("clinvar.match_variants")
        own = context.active_agi_record()["evidence_db"]
        other = str(self.genomi_home / "standalone.sqlite")
        for db in (own, other):
            self.mixed_store(db)
            self.check_counts(self.tool(RISK, db=db, gene="GENEA"), 1)
            active = self.tool(RISK, db=db, gene="GENEA", include_active_genome_index=True)
            self.assertEqual(active["context_scope"], "active_genome_index_selected")
            self.assertEqual(active["gene_context_summary"]["sample_gene_match_count"], 1)
            self.check_counts(active, 2 if db == own else 1)
            packet = self.research(PACKET, db=db, **GENE)
            scopes = [row["scope"] for row in packet["stored_research"]["records"]]
            self.assertEqual(scopes, ["private", "shared"] if db == own else ["shared"])

        self.tool("active_genome_index.revoke_access")
        blocked = self.research(PACKET, db=own, error=True, **GENE)
        self.assertEqual(blocked["status"], "active_genome_index_approval_required")
        self.check_counts(self.tool(RISK, db=other, gene="GENEA"), 1)

    def test_public_build_does_not_follow_an_approved_genome(self):
        source = vcf(self.genomi_home.parent / "build37.vcf", "1 100 rs1 A G . PASS . GT:DP:GQ 0/1:30:60", build="GRCh37")
        self.tool("genomi.parse_source", source=source["path"], genome_build="GRCh37")
        own = context.active_agi_record()["evidence_db"]
        other = str(self.genomi_home / "standalone.sqlite")
        self.mixed_store(other)
        for result, build in (
            (self.tool(RISK, gene="GENEA", db=other), "GRCh38"),
            (self.tool(RISK, gene="GENEA"), "GRCh38"),
            (self.research(PACKET, db=other, **GENE), "GRCh38"),
            (self.research(PACKET, db=own, **GENE), "GRCh37"),
        ):
            defaults = {item["parameter"]: item["value"] for item in result["defaults_applied"]}
            self.assertEqual(defaults["genome_build"], build)
            self.assertEqual(result["target"]["genome_build"], build)
        explicit = self.tool(RISK, db=other, gene="GENEA", genome_build="GRCh37")
        self.assertEqual(explicit["target"]["genome_build"], "GRCh37")

    def test_explicit_opt_out_cannot_be_overridden_by_a_matches_path(self):
        self.install_earlier_release()
        self.tool("genomi.parse_source", source=str(fx.GENOME))
        self.tool("clinvar.match_variants")
        matches = str(context.active_agi_record()["matches"])
        included = self.tool(RISK, matches=matches, gene="GENEA")
        self.assertEqual(included["context_scope"], "active_genome_index_selected")
        self.assertEqual(included["gene_context_summary"]["sample_gene_match_count"], 1)
        public = self.tool(RISK, gene="GENEA", include_active_genome_index=False)
        self.assertEqual(public["context_scope"], "public_only")
        conflict = self.tool(RISK, gene="GENEA", matches=matches, include_active_genome_index=False, error=True)
        self.assertEqual(conflict["status"], "invalid_params")
        self.assertNotIn("sample_gene_match_count", str(conflict))
        self.assertNotIn(matches, str(conflict))
