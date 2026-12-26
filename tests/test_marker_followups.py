"""Follow the presented actions across approved synthetic genomes and public lookups."""

from __future__ import annotations

from genomi.capabilities.health_markers import catalog
from genomi.runtime import context as runtime_context
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_health_markers import VCF_HEADER, _variant_row
from tests.test_rsid_coordinates import _ensembl, _snv_record


DOMAIN = "type_2_diabetes_tcf7l2"
(MARKER,) = catalog.marker_records([DOMAIN])
QUALITY = {"min_depth": 9, "min_genotype_quality": 19}


def action_for(result, name):
    (action,) = [row for row in result["evidence_envelope"]["next_actions"] if row["action"] == name]
    return action


class MarkerFollowupTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def _parse(self, name, genotype, *, build="GRCh38", labelled=True):
        locus = MARKER["locus"][build]
        row = _variant_row(
            locus["chrom"], locus["pos"], locus["ref"], MARKER["effect_allele"], genotype, depth=9, quality=19,
        )
        if labelled:
            row = row.replace("\t.\t", f"\t{MARKER['rsid']}\t", 1)
        source = self.genomi_home.parent / f"{name}.vcf"
        source.write_text(VCF_HEADER + row, encoding="utf-8")
        parsed = self.tool("genomi.parse_source", source=str(source), user_nickname=name, genome_build=build)
        return parsed["active_genome_index"]["agi_id"]

    def _public_evidence(self, result):
        action = action_for(result, "read_curated_marker_effect")
        self.assertEqual(action["operation"], "health_markers.list_domains")
        self.assertEqual(action["params"], {"domain_ids": [DOMAIN]})
        evidence = self.tool(action["operation"], **action["params"])
        self.assertEqual(evidence["evidence_envelope"]["coverage"]["consulted_sources"], ["genomi_health_marker_catalog"])
        self.assertEqual([domain["domain_id"] for domain in evidence["domains"]], [DOMAIN])
        (record,) = evidence["marker_evidence"]
        for field in ("rsid", "effect_allele", "locus", "established_effect", "established_caveats", "sources", "out_of_scope_claims"):
            self.assertEqual(record[field], MARKER[field])

    def test_named_and_previously_active_reads_keep_their_genome_and_quality_floors(self):
        first = self._parse("first", "0/1")
        initial = self.tool("variant.resolve", rsid=MARKER["rsid"], **QUALITY)
        second = self._parse("second", "1/1")
        named = self.tool(
            "variant.resolve", agi_id=first, rsid=MARKER["rsid"], min_read_depth=17, include_fail=True, **QUALITY,
        )
        for result in (initial, named):
            action = action_for(result, "read_curated_marker_effect")
            self.assertEqual(action["operation"], "health_markers.scan_markers")
            self.assertEqual(action["params"], {"domain_ids": [DOMAIN], "agi_id": first, **QUALITY})
            scan = self.tool(action["operation"], **action["params"])
            self.assertEqual(scan["evidence_envelope"]["query_scope"]["agi_id"], first)
            (call,) = scan["marker_calls"]
            self.assertEqual((call["call_state"], call["effect_allele_copies"]), ("genotype_observed", 1))

        follow = action_for(scan, "relate_user_supplied_measurements")
        self.assertEqual(follow["params"], {"agi_id": first, **QUALITY})
        paired = self.tool(follow["operation"], **follow["params"], measurements=[
            {"analyte": "fasting_glucose", "value": 95, "unit": "mg/dL", "date": "2025-04-01"},
        ])
        self.assertEqual(paired["genotypes"][0]["markers"][0]["effect_allele_copies"], 1)
        self.assertEqual(self.tool("genomi.describe_context")["active_agi_id"], second)
        active = self.tool("health_markers.scan_markers", domain_ids=[DOMAIN], **QUALITY)
        self.assertEqual(active["marker_calls"][0]["effect_allele_copies"], 2)

        by_path = self.tool(
            "health_markers.scan_markers", agi_path=runtime_context.find_agi(first)["agi_path"],
            domain_ids=[DOMAIN], **QUALITY,
        )
        self.assertEqual(by_path["marker_calls"], scan["marker_calls"])
        self.assertEqual(action_for(by_path, "relate_user_supplied_measurements"), follow)

    def test_public_and_comparison_lookups_offer_only_cited_public_evidence_even_with_one_match(self):
        self._public_evidence(self.tool("variant.resolve", rsid=MARKER["rsid"]))
        first = self._parse("first", "0/1")
        second = self._parse("second", "1/1", labelled=False)
        public = self.tool("variant.resolve", rsid=MARKER["rsid"], include_active_genome_index=False, **QUALITY)
        self.assertEqual(public["sample_context"]["searched_active_genome_indexes"], [])
        self._public_evidence(public)
        for selection in ({"include_known_active_genome_indexes": True}, {"agi_id": first, "include_active_genome_index": True}):
            result = self.tool("variant.resolve", rsid=MARKER["rsid"], **selection, **QUALITY)
            searched = result["sample_context"]["searched_active_genome_indexes"]
            self.assertEqual({row["agi_id"] for row in searched}, {first, second})
            self.assertEqual([row["agi_id"] for row in result["sample_context"]["matches"]], [first])
            self._public_evidence(result)

    def test_unresolved_genotypes_keep_public_evidence_available(self):
        first = self._parse("first", "./.")
        self._parse("second", "./.", labelled=False)
        for selection in ({"agi_id": first}, {"include_known_active_genome_indexes": True}):
            result = self.tool(
                "variant.resolve", **MARKER["locus"]["GRCh38"], alt=MARKER["effect_allele"], **selection,
            )
            self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
            self._public_evidence(result)

    def test_a_saved_scan_rechecks_approval_and_never_falls_back_to_another_genome(self):
        first = self._parse("first", "0/1")
        self._parse("second", "1/1")
        result = self.tool("variant.resolve", rsid=MARKER["rsid"], agi_id=first)
        action = action_for(result, "read_curated_marker_effect")
        self.tool("active_genome_index.revoke_access", agi_id=first)
        blocked = self.tool(action["operation"], **action["params"], error=True)
        self.assertEqual(blocked["status"], "active_genome_index_approval_required")
        for selector in ({"agi_id": ""}, {"agi_id": first, "agi_path": "other.sqlite"}):
            rejected = self.tool(action["operation"], **selector, error=True)
            self.assertEqual(rejected["status"], "invalid_params")
        self.tool("active_genome_index.approve_access", approved_by_user=True, read_targets={"rsids": [MARKER["rsid"]]})
        limited = self.tool("variant.resolve", rsid=MARKER["rsid"])
        self.assertEqual(limited["sample_context"]["count"], 1)
        self._public_evidence(limited)

    def test_public_coordinate_keeps_the_requested_build_until_a_genome_is_chosen(self):
        first = self._parse("first", "0/1", build="GRCh37", labelled=False)
        second = self._parse("second", "1/1")
        result = self.tool("variant.resolve", rsid=MARKER["rsid"], agi_id=first, **QUALITY)
        lookup = action_for(result, "fetch_rsid_coordinates")
        self.assertEqual(lookup["params"], {"rsid": MARKER["rsid"], "genome_build": "GRCh37"})
        with _ensembl(_snv_record("GRCh37", MARKER["locus"]["GRCh37"]["pos"])) as fetch:
            placement = self.tool(lookup["operation"], **lookup["params"])
        self.assertEqual(fetch.call_args.args[1], f"variation/human/{MARKER['rsid']}")
        self._public_evidence(placement)
        coordinate = action_for(placement, "resolve_public_coordinate")
        public = self.tool(coordinate["operation"], **coordinate["params"])
        self.assertEqual(public["query"]["genome_build"], "GRCh37")
        self.assertEqual(public["sample_context"]["searched_active_genome_indexes"], [])
        self._public_evidence(public)

        named = self.tool(coordinate["operation"], **coordinate["params"], agi_id=first, **QUALITY)
        (match,) = named["sample_context"]["matches"]
        self.assertEqual((match["agi_id"], match["genotype"]), (first, "0/1"))
        scan = action_for(named, "read_curated_marker_effect")
        self.assertEqual(scan["params"], {"domain_ids": [DOMAIN], "agi_id": first, **QUALITY})
        wrong = self.tool(coordinate["operation"], **coordinate["params"], agi_id=second, error=True)
        self.assertEqual(wrong["status"], "out_of_scope_for_input")

    def test_a_domain_with_no_sample_coverage_still_has_cited_public_evidence(self):
        source = self.genomi_home.parent / "uncovered.vcf"
        source.write_text(VCF_HEADER + _variant_row("1", 1000, "A", "C", "0/1", depth=30, quality=40), encoding="utf-8")
        self.tool("genomi.parse_source", source=str(source), genome_build="GRCh38")
        result = self.tool("health_markers.scan_markers", domain_ids=[DOMAIN])
        self.assertFalse(result["marker_evidence"])
        self._public_evidence(result)
