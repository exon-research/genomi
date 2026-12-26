"""Public evidence follow-ups must use the currently approved immutable snapshot."""

import json
import os
from pathlib import Path
from unittest import mock

from genomi.evidence import (
    connect_evidence,
    import_clinvar_vcf,
    init_evidence_db,
    query_genotype_support,
    query_region_callability_for_locus,
    query_sample_qc,
)
from genomi.evidence.store import gather
from genomi.operations import call_operation
from genomi.runtime import context
from tests import test_evidence_updates as fx
from tests.support.active_genome_index.migration_fixtures import registered_snapshot
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

ALLELE = "variant.gather_allele_context"
GENE = "variant.gather_gene_context"
RISK = "phenotype.plan_risk_investigation"
LOCUS = {"chrom": "1", "pos": 20, "ref": "A", "alt": "G"}
FOLLOWUPS = [
    (ALLELE, {**LOCUS, "pos": 1000}),
    (GENE, {"gene": "GENEA"}),
    (RISK, {"gene": "GENEA", "include_active_genome_index": True}),
]


def _history(path, old):
    """A prior snapshot plus enough newer unrelated positives to exhaust each page."""
    init_evidence_db(path)
    with connect_evidence(path, attach_shared=False) as db:
        for index in range(12):
            agi_path = old["agi_path"] if index == 0 else f"other-{index}.sqlite"
            snapshot = old["agi_snapshot_id"] if index == 0 else f"other-{index}"
            support = json.dumps({"agi_path": agi_path, "sample_input_ids": [snapshot, old["source_content_sha256"]]})
            call = json.dumps({"agi_path": agi_path, "quality_thresholds": {"min_depth": 1}})
            db.execute(
                """insert into sample_qc values (
                    'Old', ?, 'GRCh38', 'callset', 1, 1, 1, 0, '{}', '{}', '2999-01-01')""",
                (agi_path,),
            )
            db.execute(
                """insert into genotype_support values (
                    ?, '1', 20, 'A', 'G', 'GRCh38', 'supported', 'sample_observation',
                    '1/1', 'hom_alt', 200, 99, 'PASS', ?, '2999-01-01')""",
                (agi_path, support),
            )
            db.execute(
                """insert into region_callability values (
                    ?, '1:25-87', '1', 25, 87, 'GRCh38', 'callable', 1, 1,
                    'callability_supported', ?, '2999-01-01')""",
                (agi_path, call),
            )
        db.commit()


class GatherSnapshotTests(McpTrajectoryMixin, fx.EvidenceUpdateTestCase):
    def test_offline_migration_reapproval_and_reclassification(self):
        old = registered_snapshot(self.genomi_home)
        db = old["evidence_db"]
        _history(db, old)
        for operation, params in FOLLOWUPS:
            blocked = self.tool(operation, error=True, **(LOCUS if operation == ALLELE else params))
            self.assertEqual(blocked["status"], "active_genome_index_needs_migration")
            action, = blocked["evidence_envelope"]["next_actions"]
            self.assertEqual(action["params"], {"agi_snapshot_id": old["agi_snapshot_id"]})
        current = self.tool(action["operation"], **action["params"])["agi_snapshot_id"]
        self.tool("active_genome_index.revoke_access")
        self.tool("active_genome_index.approve_access", agi_id=old["agi_id"], approved_by_user=True)
        fresh = self.tool(ALLELE, **LOCUS)
        self.assertEqual(fresh["agi_snapshot_id"], current)
        self.assertEqual(fresh["private_sample_context"]["sample_qc"]["count"], 0)
        self.assertEqual(fresh["private_sample_context"]["genotype_support"]["count"], 0)
        region = {**LOCUS, "pos": 30}
        self.assertEqual(self.tool(ALLELE, **region)["private_sample_context"]["region_callability"]["count"], 0)

        self.tool("active_genome_index.classify_callset_qc")
        self.tool("active_genome_index.classify_genotype_support", **LOCUS, min_depth=100)
        self.tool("active_genome_index.classify_region_callability", region="1:25-87", min_depth=100)
        current_packet = self.tool(ALLELE, **LOCUS)
        self.assertTrue(current_packet["evidence_envelope"]["active_genome_index_context"]["used"])
        packet = current_packet["private_sample_context"]
        self.assertEqual(packet["sample_qc"]["count"], 1)
        self.assertEqual(packet["sample_qc"]["latest"]["sample_id"], "S")
        self.assertEqual(packet["genotype_support"]["count"], 1)
        latest = packet["genotype_support"]["latest"]
        self.assertEqual(latest["support_status"], "weak")
        self.assertEqual(latest["quality_thresholds"]["min_depth"], 100)
        self.assertEqual(latest["accepted_report_evidence_classes"], [])
        callability = self.tool(ALLELE, **region)["private_sample_context"]["region_callability"]
        self.assertEqual(callability["count"], 1)
        self.assertFalse(callability["best"]["can_support_negative_or_reference_claim"])
        self.assertEqual(callability["best"]["quality_thresholds"]["min_depth"], 100)
        # The historical rows remain available to direct store analysis.
        self.assertEqual(query_sample_qc(db, limit=20)["count"], 13)
        self.assertEqual(query_genotype_support(db, **LOCUS, limit=20)["count"], 13)
        self.assertEqual(query_region_callability_for_locus(db, "1", 30, limit=20)["count"], 13)

    def test_stale_payloads_under_current_row_keys_fail_closed(self):
        old = registered_snapshot(self.genomi_home)
        self.tool("active_genome_index.migrate", agi_snapshot_id=old["agi_snapshot_id"])
        self.tool("active_genome_index.classify_genotype_support", **LOCUS)
        self.tool("active_genome_index.classify_region_callability", region="1:25-87")
        with connect_evidence(old["evidence_db"], attach_shared=False) as db:
            db.execute(
                "update genotype_support set raw_json = json_set(raw_json, '$.sample_input_ids[0]', ?)",
                (old["agi_snapshot_id"],),
            )
            db.execute(
                "update region_callability set raw_json = json_set(raw_json, '$.agi_path', ?)",
                (old["agi_path"],),
            )
            db.commit()
        self.assertEqual(self.tool(ALLELE, **LOCUS)["private_sample_context"]["genotype_support"]["count"], 0)
        packet = self.tool(ALLELE, **{**LOCUS, "pos": 30})["private_sample_context"]
        self.assertEqual(packet["region_callability"]["count"], 0)

    def test_newer_overlapping_callability_policy_precedes_an_older_positive(self):
        old = registered_snapshot(self.genomi_home)
        self.tool("active_genome_index.migrate", agi_snapshot_id=old["agi_snapshot_id"])
        for region, depth in (("1:25-40", 1), ("chr1:25-87", 100)):
            self.tool("active_genome_index.classify_region_callability", region=region, min_depth=depth)
        result = self.tool(ALLELE, **{**LOCUS, "pos": 30})
        calls = result["private_sample_context"]["region_callability"]
        self.assertEqual(calls["best"]["callability_status"], "not_callable")
        self.assertEqual(
            [(row["quality_thresholds"]["min_depth"], row["can_support_negative_or_reference_claim"])
             for row in calls["records"]],
            [(100, False), (1, True)],
        )

    def test_public_store_works_during_migration_and_without_approval(self):
        old = registered_snapshot(self.genomi_home)
        db = self.genomi_home / "standalone.sqlite"
        _history(db, old)
        import_clinvar_vcf(fx.EARLIER_RELEASE, db, genome_build="GRCh38")
        for approved in (True, False):
            if not approved:
                self.tool("active_genome_index.revoke_access")
            for pos in (20, 30):
                with mock.patch("genomi.operations.registry.agi_access.reference_state_for_call") as check:
                    packet = self.tool(ALLELE, db=str(db), **{**LOCUS, "pos": pos})["private_sample_context"]
                check.assert_not_called()
                for key in ("sample_qc", "genotype_support", "region_callability"):
                    self.assertEqual(packet[key]["count"], 0)
            self.assertEqual(self.tool(GENE, db=str(db), gene="GENEA")["clinvar_gene"]["total_records"], 1)

    def test_switching_approved_users_and_revocation_during_gather(self):
        locus = {**LOCUS, "pos": 1000}
        for name, genotype in (("Alpha", "0/1"), ("Beta", "1/1")):
            path = self.genomi_home.parent / f"{name}.vcf"
            path.write_text(fx.GENOME.read_text().replace("0/1:40:99", f"{genotype}:40:99", 1))
            self.tool("genomi.parse_source", source=str(path), user_nickname=name)
            self.tool("active_genome_index.classify_genotype_support", **locus)
        other = context.active_agi_record()
        self.tool("active_genome_index.select_user", nickname="Alpha")
        refused = self.tool(ALLELE, error=True, db=other["evidence_db"], **locus)
        self.assertEqual(refused["status"], "active_genome_index_approval_required")
        selected = self.tool(ALLELE, **locus)["private_sample_context"]["genotype_support"]
        self.assertEqual(selected["latest"]["sample_observation"]["genotype"], "0/1")
        original = gather.query_genotype_support

        def revoke_after_read(*args, **kwargs):
            result = original(*args, **kwargs)
            context.revoke_agi_access()
            return result

        with mock.patch.object(gather, "query_genotype_support", side_effect=revoke_after_read):
            self.assertEqual(self.tool(ALLELE, error=True, **locus)["status"], "active_genome_index_approval_required")

    def test_lookup_reports_actual_profile_reads_even_without_a_matching_site(self):
        profile = self.parse(fx.GENOME)
        self.parse(fx.OTHER_GENOME)
        for request in ({"agi_id": profile["agi_id"]},
                        {"include_active_genome_index": False, "include_known_active_genome_indexes": True}):
            for pos in (1000, 9999):
                with self.subTest(request=request, pos=pos):
                    result = self.tool("variant.resolve", **request, **{**LOCUS, "pos": pos})
                    envelope = result["evidence_envelope"]
                    self.assertTrue(envelope["active_genome_index_context"]["used"])
                    self.assertIn("active_genome_index", envelope["coverage"]["consulted_sources"])
                    self.assertEqual(result["sample_context"]["count"], int(pos == 1000))
        public = call_operation("variant.resolve", dict(LOCUS, include_active_genome_index=False))
        envelope = public["evidence_envelope"]
        self.assertFalse(envelope["personal_context"]["uses_personal_dna"])
        self.assertFalse("active_genome_index" in envelope["coverage"]["consulted_sources"])

    def test_stale_matches_propose_a_separate_write_for_one_approved_profile(self):
        self.install_earlier_release()
        profiles = []
        for name, genotype in (("First", "0/1"), ("Second", "1/1")):
            genome = self.genomi_home.parent / f"{name}.vcf"
            genome.write_text(fx.GENOME.read_text().replace("0/1:40:99", f"{genotype}:40:99", 1))
            self.tool("genomi.parse_source", source=str(genome), user_nickname=name)
            self.tool("clinvar.match_variants")
            profiles.append(context.active_agi_record())
        first, second = profiles
        before = [Path(profile["matches"]).read_bytes() for profile in profiles]
        self.install_later_release()
        locus = {**LOCUS, "pos": 1000}
        lookup = self.tool("variant.resolve", agi_id=first["agi_id"], **locus)
        self.assertEqual(lookup["sample_context"]["matches"][0]["genotype"], "0/1")
        self.assertTrue(lookup["public_context"]["clinvar_release_gap"])
        action, = (a for a in lookup["evidence_envelope"]["next_actions"] if a.get("operation") == "clinvar.match_variants")
        self.assertEqual(action["params"], {"agi_id": first["agi_id"], "genome_build": "GRCh38"})
        both = self.tool("variant.resolve", include_known_active_genome_indexes=True, **locus)
        self.assertEqual(len(both["sample_context"]["matches"]), 2)
        self.assertEqual([a for a in both["evidence_envelope"].get("next_actions", [])
                          if a.get("operation") == "clinvar.match_variants"], [])
        self.tool("active_genome_index.select_user", nickname="First")
        for op, query in FOLLOWUPS:
            gap = self.tool(op, **query)
            self.assertEqual(gap["status"], "materialization_incomplete")
            self.assertEqual(gap["evidence_envelope"]["next_actions"], [action])
        self.tool("active_genome_index.select_user", nickname="Second")
        conflict = self.tool(action["operation"], error=True, agi_path=second["agi_path"], **action["params"])
        self.assertEqual(conflict["error"], "invalid_params")
        self.assertEqual([Path(profile["matches"]).read_bytes() for profile in profiles], before)
        self.tool(action["operation"], **action["params"])
        self.assertEqual(context.active_agi_record()["agi_id"], second["agi_id"])
        self.assertEqual(Path(second["matches"]).read_bytes(), before[1])
        self.assertEqual(self.tool(GENE, gene="GENEA")["status"], "materialization_incomplete")
        self.tool("active_genome_index.select_user", nickname="First")
        refreshed = self.tool(GENE, gene="GENEA")
        self.assertEqual(refreshed["sample_matches"]["total_records"], 1)
        self.assertEqual(refreshed["sources"]["clinvar_source_version"], "2026-02-02")
        self.assertNotEqual(Path(first["matches"]).read_bytes(), before[0])
        self.tool("active_genome_index.select_user", nickname="Second")
        context.revoke_agi_access(agi_id=first["agi_id"])
        refused = self.tool(action["operation"], error=True, **action["params"])
        self.assertEqual(refused["error"], "active_genome_index_approval_required")
        self.assertEqual(Path(second["matches"]).read_bytes(), before[1])

    def test_match_snapshot_and_digest_are_required_even_when_file_metadata_agrees(self):
        self.install_earlier_release()
        self.tool("genomi.parse_source", source=str(fx.GENOME))
        self.tool("clinvar.match_variants")
        matches = Path(context.active_agi_record()["matches"])
        manifest = Path(f"{matches}.genomi-manifest.json")
        saved = manifest.read_text()
        manifest.write_text(json.dumps({**json.loads(saved), "sample_input_id": "different-snapshot"}))
        for operation, params in FOLLOWUPS:
            gap = self.tool(operation, **params)
            self.assertEqual(gap["status"], "materialization_incomplete")
            self.assertEqual(gap["evidence_envelope"]["next_actions"][0]["operation"], "clinvar.match_variants")
        for field, value in (
            ("source_version", []), ("source_sha256", ""), ("genome_build", "GRCh37"),
        ):
            with self.subTest(field=field):
                partial = json.loads(saved)
                partial["clinvar_evidence"][field] = value
                manifest.write_text(json.dumps(partial))
                self.assertEqual(self.tool(GENE, gene="GENEA")["status"], "materialization_incomplete")
        manifest.write_text(saved)
        self.assertEqual(self.tool(GENE, gene="GENEA")["sample_matches"]["total_records"], 1)
        stamp = matches.stat()
        matches.write_text(matches.read_text().replace("0/1", "1/1"))
        os.utime(matches, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(self.tool(GENE, gene="GENEA")["status"], "materialization_incomplete")

    def test_imported_allele_and_gene_agree_on_release_and_evidence(self):
        db = self.genomi_home / "standalone.sqlite"
        import_clinvar_vcf(fx.EARLIER_RELEASE, db, genome_build="GRCh38", source_version="synthetic")
        for operation, query in FOLLOWUPS[:2]:
            result = self.tool(operation, db=str(db), **query)
            self.assertEqual(result["sources"]["clinvar_source_version"], "synthetic")
            self.assertEqual(result["evidence_envelope"]["finding_state"], "evidence_present")
            self.assertNotIn("agi_snapshot_id", result)
        empty = self.tool(ALLELE, db=str(db), **LOCUS)
        self.assertEqual(empty["evidence_envelope"]["finding_state"], "not_observed_in_consulted_scope")
        self.assertFalse(empty["evidence_envelope"]["negative_inference"]["allowed"])

    def test_valid_matches_cannot_authorize_other_stores_private_notes(self):
        db = self.genomi_home / "standalone.sqlite"
        self.install_earlier_release()
        self.tool("genomi.parse_source", source=str(fx.GENOME))
        self.tool("clinvar.match_variants")
        active = context.active_agi_record()
        matches = str(active["matches"])
        for operation, query in FOLLOWUPS[:2]:
            target = {"type": "gene" if operation == GENE else "variant", **query}
            for store, label, scope in (
                (db, "external-personal", "private"),
                (db, "external-shared", "shared"),
                (active["evidence_db"], "approved-personal", "private"),
            ):
                call_operation("research.record", {
                    "db": str(store), "scope": scope, "sync_shared": False,
                    "payload": {
                        "target": target, "source": {"title": label, "url": f"https://example.test/{label}"},
                        "finding": {"text": label},
                    },
                })
            external = self.tool(operation, db=str(db), matches=matches, **query)
            self.assertIn("external-shared", str(external["research_evidence"]))
            self.assertNotIn("external-personal", str(external))
            active_result = self.tool(operation, **query)
            self.assertIn("approved-personal", str(active_result["research_evidence"]))
