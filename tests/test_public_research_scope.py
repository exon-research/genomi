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

    def test_public_operations_keep_gathers_public_with_an_approved_profile(self):
        self.install_earlier_release()
        profile = self.parse(fx.GENOME)
        self.tool("clinvar.match_variants")
        locus = {"chrom": "1", "pos": 1000, "ref": "A", "alt": "G"}
        self.tool("active_genome_index.classify_genotype_support", **locus)
        plan = self.tool(RISK, gene="GENEA", include_active_genome_index=False)
        for hint in plan["evidence_envelope"]["next_actions"]:
            self.assertIn("agi_id", hint["missing_inputs"])
            self.assertNotIn("params", hint)
        hpo = self.tool(
            "phenotype.compare_gene_hpo_evidence", genes=["GENEA", "GENEB"], phenotypes=["test-only"],
            use_hpo_annotations=False, search_stored_research=False,
        )
        actions = [
            next(a for a in source["next_actions"] if a["operation"] == "variant.gather_gene_context")
            for source in (plan, hpo if "next_actions" in hpo else hpo["evidence_envelope"])
        ]
        for target in (GENE, {"target_type": "variant", **locus}):
            packet = self.research(PACKET, **target, genome_build="GRCh37")
            actions.append(next(a for a in packet["available_operations"] if a["tool"].startswith("variant.gather_")))
            self.assertEqual(actions[-1]["params"]["genome_build"], "GRCh37")
        for action in actions:
            params = action["params"]
            self.assertIs(params["include_active_genome_index"], False)
            name = action.get("tool") or action["operation"]
            result = self.tool(name, **params)
            self.assertNotIn("agi_snapshot_id", result)
            self.assertNotIn(profile["agi_id"], json.dumps(result))
            if "sample_matches" in result:
                self.assertIsNone(result["sample_matches"])
            if "private_sample_context" in result:
                self.assertEqual(result["private_sample_context"]["genotype_support"]["count"], 0)
        public = self.tool("variant.gather_allele_context", **locus, db=profile["evidence_db"], include_active_genome_index=False)
        self.assertEqual(public["private_sample_context"]["genotype_support"]["count"], 0)
        self.assertNotIn("agi_snapshot_id", public)

    def test_personal_followups_bind_the_original_approved_profile(self):
        self.install_earlier_release()
        original = self.parse(fx.GENOME)
        missing = self.tool(RISK, gene="GENEA", include_active_genome_index=True)
        scan = next(a for a in missing["next_actions"] if a["operation"] == "clinvar.scan_candidates")
        self.assertEqual(scan["params"]["agi_id"], original["agi_id"])
        self.tool("clinvar.match_variants")
        active = self.tool(RISK, gene="GENEA", include_active_genome_index=True)
        gather = "variant.gather_gene_context"
        plan = next(a for a in active["next_actions"] if a["operation"] == gather)
        packet = self.research(PACKET, db=original["evidence_db"], **GENE)
        action = next(a for a in packet["available_operations"] if a["tool"] == gather)
        self.assertEqual(plan["params"], action["params"])
        self.assertNotIn("required_params", action)
        self.assertEqual(action["params"]["agi_id"], original["agi_id"])
        second = self.parse(fx.OTHER_GENOME)
        self.assertNotEqual(second["agi_id"], original["agi_id"])
        result = self.tool(gather, **action["params"])
        self.assertEqual(result["agi_snapshot_id"], original["agi_snapshot_id"])
        self.assertEqual(result["sample_matches"]["total_records"], 1)
        implicit = self.tool(gather, gene="GENEA")
        self.assertEqual(implicit["agi_snapshot_id"], second["agi_snapshot_id"])
        self.tool("active_genome_index.revoke_access", agi_id=original["agi_id"])
        denied = self.tool(gather, error=True, **action["params"])
        self.assertEqual(denied["status"], "active_genome_index_approval_required")
        self.assertEqual(self.tool(gather, gene="GENEA")["agi_snapshot_id"], second["agi_snapshot_id"])

    def test_explicit_gather_scope_handles_user_stores_and_conflicts(self):
        gather = "variant.gather_gene_context"
        denied = self.tool(gather, gene="GENEA", include_active_genome_index=True, error=True)
        self.assertNotIn("agi_snapshot_id", denied)
        self.install_earlier_release()
        profile = self.parse(fx.GENOME)
        self.tool("clinvar.match_variants")
        db = str(self.genomi_home / "external.sqlite")
        self.mixed_store(db)
        plan = self.tool(RISK, db=db, gene="GENEA")
        packet = self.research(PACKET, db=db, **GENE)
        for action in (
            next(a for a in plan["next_actions"] if a["operation"] == gather),
            next(a for a in packet["available_operations"] if a["tool"] == gather),
        ):
            self.assertEqual(action["required_params"], ["db"])
            self.assertNotIn(db, json.dumps(action))
            public = self.tool(gather, db=db, **action["params"])
            self.assertNotIn("agi_snapshot_id", public)
            self.assertIn("amberstone", json.dumps(public))
            self.assertNotIn("violetstone", json.dumps(public))
        for extra in ({"agi_id": profile["agi_id"]}, {"matches": profile["matches"]}):
            conflict = self.tool(gather, gene="GENEA", include_active_genome_index=False, error=True, **extra)
            self.assertEqual(conflict["status"], "invalid_params")

    def test_public_and_personal_allele_options_retain_the_build_and_approval_boundary(self):
        locus = {"chrom": "1", "pos": 1000, "ref": "A", "alt": "G"}
        first = self.parse(fx.GENOME)
        gather = "variant.gather_allele_context"
        public = self.tool(gather, **locus, genome_build="GRCh37", include_active_genome_index=False)
        options = {row["component"]: row for row in public["evidence_options"]}
        self.assertNotIn("target", options["sample_genotype_support"])
        self.assertEqual(options["sample_genotype_support"]["missing_inputs"], ["agi_id"])
        target = options["public_population_frequency"]["target"]
        self.assertEqual(target, {**locus, "genome_build": "GRCh37", "dataset": "gnomad_r2_1"})

        active = self.tool(gather, **locus)
        hint = next(row for row in active["evidence_options"] if row["component"] == "sample_genotype_support")
        self.assertEqual(hint["target"], {**locus, "genome_build": "GRCh38", "agi_id": first["agi_id"]})
        second = self.parse(fx.OTHER_GENOME)
        self.assertNotEqual(first["agi_id"], second["agi_id"])
        check = self.tool(hint["available_operation"], **hint["target"])
        self.assertEqual(check["agi_snapshot_id"], first["agi_snapshot_id"])
        self.tool("active_genome_index.revoke_access", agi_id=first["agi_id"])
        blocked = self.tool(hint["available_operation"], error=True, **hint["target"])
        self.assertEqual(blocked["status"], "active_genome_index_approval_required")

    def test_phenotype_followups_request_the_review_and_original_store(self):
        db = str(self.genomi_home / "external.sqlite")
        self.mixed_store(db)
        self.parse(fx.GENOME)
        evidence = self.tool(
            "phenotype.compare_gene_hpo_evidence", genes=["GENEA", "GENEB"], phenotypes=["test-only"],
            use_hpo_annotations=False, search_stored_research=False, db=db,
        )
        actions = {item["operation"]: item for item in evidence.get("next_actions", evidence["evidence_envelope"]["next_actions"])}
        write = actions["research.record"]
        self.assertEqual(write["params"], {"scope": "shared"})
        self.assertEqual(set(write["required_params"]), {"payload", "db"})
        gather = actions["variant.gather_gene_context"]
        self.assertEqual(gather["required_params"], ["db"])
        result = self.tool(gather["operation"], **gather["params"], db=db)
        self.assertIn("amberstone", json.dumps(result))
        self.assertNotIn("violetstone", json.dumps(result))
        self.assertNotIn("agi_snapshot_id", result)
