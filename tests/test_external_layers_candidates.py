from __future__ import annotations

import json
import tempfile
from pathlib import Path

from genomi.capabilities.clinvar.static_annotation import (
    run_static_genotype_support,
)
from genomi.interfaces.presentation import present_result
from genomi.evidence import (
    extract_clinvar_candidates,
    import_clinvar_vcf,
    import_population_vcf,
    match_clinvar_variants,
    record_research_findings,
)
from tests.support.capabilities.external_layers import (
    TINY_CLINVAR,
    TINY_POPULATION,
    TINY_VCF,
    EvidenceImportTestBase,
)


class CandidateInventoryTests(EvidenceImportTestBase):
    def test_qualified_pathogenic_label_keeps_its_evidence_group_and_qualifier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            matches = Path(tmp) / "calls.jsonl"
            matches.write_text(json.dumps({
                "match_provenance": {"match_basis": "exact_allele"},
                "sample_variant": {"chrom": "3", "pos": 219, "ref": "G", "alt": "A", "filter": "PASS",
                                   "genotype": "0/1", "depth": "42", "genotype_quality": "90"},
                "clinvar": {"clinical_significance": "Likely_pathogenic,_low_penetrance",
                            "review_status": "criteria_provided,_single_submitter", "gene_info": "GENE1:1",
                            "conditions": "condition", "clinvar_id": "28"},
            }) + "\n")
            only, = extract_clinvar_candidates(matches)["candidate_inventory"]
            self.assertEqual(only["evidence_groups"], ["clinvar_p_lp"])
            self.assertEqual(sorted(only["tags"]), [
                "clinvar_low_penetrance", "low_review_status", "population_evidence_not_checked",
            ])
            self.assertIn("low_penetrance_or_carrier_context", only["buckets"])

    def test_candidate_inventory_exposes_decision_points(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "evidence.sqlite"
            matches = Path(tmp) / "matches.jsonl"
            output = Path(tmp) / "candidates.json"
            import_clinvar_vcf(TINY_CLINVAR, db, source_version="fixture")
            import_population_vcf(TINY_POPULATION, db, source="tiny_pop", source_version="pop_fixture")
            match_clinvar_variants(TINY_VCF, db, matches)

            result = extract_clinvar_candidates(matches, db, output)

            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["summary"]["total_match_records"], 2)
            self.assertEqual(result["summary"]["selected_candidate_variants"], 2)
            view = result["evidence_view"]
            self.assertEqual(view["task_profile"]["profile_id"], "clinvar_candidate_scan")
            self.assertEqual(view["coverage_state"], "data_returned")
            self.assertEqual(view["coverage"]["candidate_count"], len(result["candidate_matrix"]))
            self.assertEqual(view["candidate_matrix"], result["candidate_matrix"])
            self.assertEqual(result["top_observed_candidate"], result["candidate_matrix"][0]["candidate_id"])
            self.assertEqual(result["evidence_envelope"]["personal_context"]["source"], "clinvar_matches")
            self.assertTrue(view["agent_decision_required"])
            self.assertEqual(result["candidate_inventory"][0]["variant"]["pos"], 10257)
            self.assertIn("clinvar_vus", result["candidate_inventory"][0]["tags"])
            self.assertIn("low_review_status", result["candidate_inventory"][0]["tags"])
            self.assertIn("population_evidence_present", result["candidate_inventory"][0]["tags"])
            self.assertIn("population_frequency_common", result["candidate_inventory"][0]["tags"])
            self.assertIn("clinvar_vus", result["candidate_inventory"][0]["buckets"])
            self.assertIn("population_common_context", result["candidate_inventory"][0]["buckets"])
            self.assertIn("bucket_counts", result["summary"])
            self.assertEqual(result["candidate_buckets"][0]["bucket"], "clinvar_vus")
            self.assertEqual(result["candidate_inventory"][0]["population_evidence"]["status"], "present")
            self.assertEqual(result["candidate_inventory"][0]["population_evidence"]["max_global_allele_frequency"], 0.05)
            self.assertEqual(
                result["candidate_inventory"][0]["population_evidence"]["freshness"]["status"],
                "available",
            )
            self.assertEqual(result["candidate_inventory"][0]["genotype_support"]["support_status"], "not_checked")
            self.assertTrue(
                any(
                    "genotype_support status not_checked" in point
                    for point in result["candidate_inventory"][0]["decision_points"]
                )
            )
            self.assertTrue(Path(result["manifest_path"]).exists())
            review_groups = result["candidate_review_groups"]
            self.assertEqual(review_groups["policy_id"], "clinvar_candidate_review_groups_v1")
            self.assertEqual(review_groups["group_count"], 4)
            self.assertIn(["uncertain_or_conflicting", 1], review_groups["group_counts_by_type"])
            self.assertIn(["benign_or_counterevidence", 1], review_groups["group_counts_by_type"])
            self.assertTrue(
                any(
                    group["group_type"] == "uncertain_or_conflicting"
                    and group["candidate_ids"] == ["variant:1-10257-A-C"]
                    for group in review_groups["groups"]
                )
            )

            cached = extract_clinvar_candidates(matches, db, output)
            self.assertEqual(cached["status"], "cached")
            self.assertEqual(cached["summary"]["selected_candidate_variants"], 2)
            self.assertEqual(cached["evidence_view"]["task_profile"]["profile_id"], "clinvar_candidate_scan")

            record_research_findings(
                db,
                {
                    "findings": [
                        {
                            "target": {"type": "gene", "gene": "GENE1"},
                            "source": {
                                "title": "Example Gene Source",
                                "url": "https://example.test/candidate-cache-gene",
                                "accessed_at": "2026-05-05T00:00:00+00:00",
                            },
                            "finding": {"text": "Short research text.", "summary": "Research summary."},
                        }
                    ]
                },
            )
            cached_after_record = extract_clinvar_candidates(matches, db, output)
            self.assertEqual(cached_after_record["status"], "cached")

    def test_candidate_inventory_uses_stored_genotype_support_as_source_of_truth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "evidence.sqlite"
            matches = Path(tmp) / "matches.jsonl"
            output = Path(tmp) / "candidates.json"
            import_clinvar_vcf(TINY_CLINVAR, db, source_version="fixture")
            match_clinvar_variants(TINY_VCF, db, matches)
            run_static_genotype_support(
                TINY_VCF,
                "1",
                10257,
                "A",
                "C",
                evidence_db=db,
                agi_path=Path(tmp) / "active-genome-index.sqlite",
                min_depth=100,
            )

            result = extract_clinvar_candidates(matches, db, output)
            candidate = result["candidate_inventory"][0]

            self.assertEqual(candidate["genotype_support"]["source"], "private_db")
            self.assertEqual(candidate["genotype_support"]["support_status"], "weak")
            self.assertIn("quality_or_low_call_support_context", candidate["buckets"])
            self.assertTrue(any("genotype_support status weak" in point for point in candidate["decision_points"]))

    def test_candidate_inventory_marks_population_frequency_context_without_rescoring(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "evidence.sqlite"
            matches = Path(tmp) / "matches.jsonl"
            output = Path(tmp) / "candidates.json"
            import_clinvar_vcf(TINY_CLINVAR, db, source_version="fixture")
            import_population_vcf(TINY_POPULATION, db, source="tiny_pop", source_version="pop_fixture")
            matches.write_text(
                "\n".join(
                    [
                        '{"match_provenance":{"match_basis":"exact_allele"},'
                        '"sample_variant":{"chrom":"1","pos":10250,"ref":"A","alt":"C","filter":"PASS",'
                        '"genotype":"0/1","depth":"20","genotype_quality":"60"},'
                        '"clinvar":{"clinical_significance":"Pathogenic","review_status":"criteria_provided,_single_submitter",'
                        '"gene_info":"GENE1:1","conditions":"condition","clinvar_id":"12345"}}',
                        '{"match_provenance":{"match_basis":"exact_allele"},'
                        '"sample_variant":{"chrom":"1","pos":99999,"ref":"A","alt":"G","filter":"PASS",'
                        '"genotype":"0/1","depth":"20","genotype_quality":"60"},'
                        '"clinvar":{"clinical_significance":"Pathogenic","review_status":"criteria_provided,_single_submitter",'
                        '"gene_info":"GENE2:2","conditions":"condition","clinvar_id":"67890"}}',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            result = extract_clinvar_candidates(matches, db, output)

            common = next(candidate for candidate in result["candidate_inventory"] if candidate["variant"]["pos"] == 10250)
            less_common = next(candidate for candidate in result["candidate_inventory"] if candidate["variant"]["pos"] == 99999)
            self.assertIn("population_frequency_context_needed", common["tags"])
            self.assertIn("population_homozygotes_present", common["tags"])
            self.assertIn("clinvar_p_lp_population_context_needed", common["buckets"])
            self.assertIn("heterozygous_p_lp_context_needed", common["buckets"])
            self.assertEqual(common["clinvar_triage_score"], less_common["clinvar_triage_score"])

    def test_candidate_inventory_reads_composite_clinsig_components(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            matches = Path(tmp) / "matches.jsonl"
            matches.write_text(
                "\n".join(
                    [
                        '{"match_provenance":{"match_basis":"exact_allele"},'
                        '"sample_variant":{"chrom":"1","pos":10250,"ref":"A","alt":"C","filter":"PASS",'
                        '"genotype":"0/1","depth":"20","genotype_quality":"60"},'
                        '"clinvar":{"clinical_significance":"Conflicting_classifications_of_pathogenicity|protective",'
                        '"review_status":"criteria_provided,_conflicting_classifications","gene_info":"GENE1:1",'
                        '"conditions":"condition","clinvar_id":"123"}}',
                        '{"match_provenance":{"match_basis":"exact_allele"},'
                        '"sample_variant":{"chrom":"14","pos":94847262,"ref":"T","alt":"A","filter":"PASS",'
                        '"genotype":"0/1","depth":"35","genotype_quality":"60"},'
                        '"clinvar":{"clinical_significance":"Pathogenic/Pathogenic,_low_penetrance|other",'
                        '"review_status":"criteria_provided,_multiple_submitters,_no_conflicts","gene_info":"SERPINA1:5265",'
                        '"conditions":"Alpha-1-antitrypsin_deficiency|PI_S","clinvar_id":"17969"}}',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            result = extract_clinvar_candidates(matches)
            by_pos = {candidate["variant"]["pos"]: candidate for candidate in result["candidate_inventory"]}

            self.assertEqual(result["summary"]["selected_candidate_variants"], 2)
            conflict = by_pos[10250]
            self.assertIn("clinvar_conflicting", conflict["tags"])
            self.assertIn("clinvar_association_or_risk", conflict["tags"])
            self.assertIn("population_evidence_not_checked", conflict["tags"])
            self.assertIn("clinvar_conflicting", conflict["buckets"])
            self.assertIn("risk_factor_or_association", conflict["buckets"])
            self.assertEqual(conflict["population_evidence"]["status"], "not_checked")
            self.assertIn("population_evidence_not_checked", conflict["tags"])

            low_penetrance = by_pos[94847262]
            self.assertIn("clinvar_p_lp", low_penetrance["evidence_groups"])
            self.assertIn("clinvar_strict_p_lp", low_penetrance["tags"])
            self.assertIn("clinvar_low_penetrance", low_penetrance["tags"])
            self.assertIn("low_penetrance_or_carrier_context", low_penetrance["buckets"])
            self.assertIn("heterozygous_p_lp_context_needed", low_penetrance["buckets"])
            carrier_groups = [
                group
                for group in result["candidate_review_groups"]["groups"]
                if group["group_type"] == "carrier_relevance"
            ]
            self.assertEqual(len(carrier_groups), 1)
            self.assertEqual(carrier_groups[0]["candidate_ids"], ["variant:14-94847262-T-A"])
            self.assertEqual(carrier_groups[0]["zygosity_counts"], [["heterozygous", 1]])

    def test_candidate_inventory_selects_source_evidence_groups_not_intents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            matches = Path(tmp) / "matches.jsonl"
            matches.write_text(
                "\n".join(
                    [
                        '{"match_provenance":{"match_basis":"exact_allele"},'
                        '"sample_variant":{"chrom":"1","pos":10250,"ref":"A","alt":"C","filter":"PASS",'
                        '"genotype":"0/1","depth":"20","genotype_quality":"60"},'
                        '"clinvar":{"clinical_significance":"association","review_status":"no_assertion_criteria_provided",'
                        '"gene_info":"GENE1:1","conditions":"common trait","clinvar_id":"123"}}',
                        '{"match_provenance":{"match_basis":"exact_allele"},'
                        '"sample_variant":{"chrom":"1","pos":10257,"ref":"A","alt":"G","filter":"PASS",'
                        '"genotype":"0/1","depth":"20","genotype_quality":"60"},'
                        '"clinvar":{"clinical_significance":"drug_response","review_status":"criteria_provided,_single_submitter",'
                        '"gene_info":"GENE2:2","conditions":"drug response","clinvar_id":"456"}}',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            default_result = extract_clinvar_candidates(matches)
            self.assertEqual(default_result["summary"]["selected_candidate_variants"], 2)
            self.assertIn(
                ["clinvar_risk_association_protective", 1],
                default_result["summary"]["available_evidence_group_counts"],
            )
            self.assertIn(["clinvar_drug_response", 1], default_result["summary"]["available_evidence_group_counts"])
            self.assertIn("candidate_review_groups", default_result)
            self.assertIn(["risk_association", 1], default_result["candidate_review_groups"]["group_counts_by_type"])
            self.assertIn(["drug_response", 1], default_result["candidate_review_groups"]["group_counts_by_type"])

            risk_result = extract_clinvar_candidates(
                matches,
                evidence_groups=["clinvar_risk_association_protective"],
            )
            self.assertEqual(risk_result["summary"]["selected_candidate_variants"], 1)
            self.assertEqual(risk_result["candidate_inventory"][0]["variant"]["pos"], 10250)
            self.assertIn("clinvar_risk_association_protective", risk_result["candidate_inventory"][0]["evidence_groups"])

            drug_result = extract_clinvar_candidates(
                matches,
                evidence_groups=["clinvar_drug_response"],
            )
            self.assertEqual(drug_result["summary"]["selected_candidate_variants"], 1)
            self.assertEqual(drug_result["candidate_inventory"][0]["variant"]["pos"], 10257)
            self.assertIn("clinvar_drug_response", drug_result["candidate_inventory"][0]["evidence_groups"])

    def test_capped_inventory_reserves_room_for_every_evidence_group(self) -> None:
        def match(pos: int, significance: str, genotype: str = "0/1") -> str:
            return json.dumps(
                {
                    "match_provenance": {"match_basis": "exact_allele"},
                    "sample_variant": {
                        "chrom": "1", "pos": pos, "ref": "A", "alt": "C", "filter": "PASS",
                        "genotype": genotype, "depth": "20", "genotype_quality": "60",
                    },
                    "clinvar": {
                        "clinical_significance": significance,
                        "review_status": "criteria_provided,_single_submitter",
                        "gene_info": "GENE1:1", "conditions": "condition", "clinvar_id": str(pos),
                    },
                }
            )

        rows = [match(1000 + index, "Conflicting_classifications_of_pathogenicity") for index in range(40)]
        rows += [match(2000 + index, "risk_factor") for index in range(6)]
        rows.append(match(2999, "risk_factor", genotype="1/1"))
        rows += [match(3000 + index, "Pathogenic") for index in range(4)]
        with tempfile.TemporaryDirectory() as tmp:
            matches = Path(tmp) / "matches.jsonl"
            matches.write_text("\n".join(rows) + "\n", encoding="utf-8")

            result = extract_clinvar_candidates(matches, limit=24)
            risk_only = extract_clinvar_candidates(
                matches, limit=24, evidence_groups=["clinvar_risk_association_protective"]
            )

        self.assertEqual(result["summary"]["emitted_candidate_variants"], 24)
        by_group = {group["group"]: group for group in result["candidates_by_evidence_group"]}
        self.assertEqual(
            {name: (group["selected"], group["emitted"]) for name, group in by_group.items()},
            {
                "clinvar_p_lp": (4, 4),
                "clinvar_conflicting": (40, 18),
                "clinvar_risk_association_protective": (7, 2),
            },
        )
        self.assertEqual(
            by_group["clinvar_risk_association_protective"]["candidates"][0],
            {
                "variant": "1-2999-A-C",
                "clinvar_ids": ["2999"],
                "match_basis": "exact_allele",
                "filter": "PASS",
                "genotype_filter": None,
                "depth": "20",
                "genotype_quality": "60",
                "rsid": None,
                "genes": ["GENE1"],
                "genotype": "1/1",
                "homozygous_alternate": True,
                "clinical_significance": ["risk_factor"],
                "review_status": ["criteria_provided,_single_submitter"],
                "conditions": ["condition"],
                "global_allele_frequency": None,
                "genotype_support": "not_checked",
            },
        )
        emitted_risk = [
            candidate["variant"]["pos"]
            for candidate in result["candidate_inventory"]
            if "clinvar_risk_association_protective" in candidate["evidence_groups"]
        ]
        self.assertEqual(emitted_risk[0], 2999)
        scores = [candidate["clinvar_triage_score"] for candidate in result["candidate_inventory"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        risk_lens = next(
            group
            for group in result["available_evidence_groups"]
            if group["group"] == "clinvar_risk_association_protective"
        )
        self.assertEqual(
            risk_lens["how_to_select"],
            {
                "operation": "clinvar.scan_candidates",
                "params": {"evidence_groups": ["clinvar_risk_association_protective"]},
            },
        )
        self.assertEqual(
            [(group["group"], group["selected"], group["emitted"]) for group in risk_only["candidates_by_evidence_group"]],
            [("clinvar_risk_association_protective", 7, 7)],
        )

    def test_presented_scan_shows_candidates_from_every_evidence_group(self) -> None:
        def match(pos: int, significance: str) -> str:
            return json.dumps(
                {
                    "match_provenance": {"match_basis": "exact_allele"},
                    "sample_variant": {
                        "chrom": "1", "pos": pos, "ref": "A", "alt": "C", "filter": "PASS",
                        "genotype": "0/1", "depth": "20", "genotype_quality": "60",
                    },
                    "clinvar": {
                        "clinical_significance": significance,
                        "review_status": "criteria_provided,_single_submitter",
                        "gene_info": "GENE1:1", "conditions": "condition", "clinvar_id": str(pos),
                    },
                }
            )

        rows = [match(1000 + index, "Pathogenic") for index in range(30)]
        rows += [match(2000 + index, "risk_factor") for index in range(30)]
        with tempfile.TemporaryDirectory() as tmp:
            matches = Path(tmp) / "matches.jsonl"
            matches.write_text("\n".join(rows) + "\n", encoding="utf-8")
            presented = present_result("clinvar.scan_candidates", extract_clinvar_candidates(matches))

        shown = {group["group"]: len(group["candidates"]) for group in presented["candidates_by_evidence_group"]}
        self.assertEqual(shown, {"clinvar_p_lp": 30, "clinvar_risk_association_protective": 30})

    def test_candidate_review_groups_use_full_selected_inventory_when_display_limited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            matches = Path(tmp) / "matches.jsonl"
            matches.write_text(
                "\n".join(
                    [
                        '{"match_provenance":{"match_basis":"exact_allele"},'
                        '"sample_variant":{"chrom":"1","pos":10250,"ref":"A","alt":"C","filter":"PASS",'
                        '"genotype":"0/1","depth":"20","genotype_quality":"60"},'
                        '"clinvar":{"clinical_significance":"association","review_status":"no_assertion_criteria_provided",'
                        '"gene_info":"GENE1:1","conditions":"common trait","clinvar_id":"123"}}',
                        '{"match_provenance":{"match_basis":"exact_allele"},'
                        '"sample_variant":{"chrom":"1","pos":10257,"ref":"A","alt":"G","filter":"PASS",'
                        '"genotype":"0/1","depth":"20","genotype_quality":"60"},'
                        '"clinvar":{"clinical_significance":"drug_response","review_status":"criteria_provided,_single_submitter",'
                        '"gene_info":"GENE2:2","conditions":"drug response","clinvar_id":"456"}}',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            result = extract_clinvar_candidates(matches, limit=1)

            self.assertEqual(result["summary"]["selected_candidate_variants"], 2)
            self.assertEqual(result["summary"]["emitted_candidate_variants"], 1)
            self.assertTrue(result["summary"]["truncated"])
            self.assertEqual(len(result["candidate_inventory"]), 1)
            self.assertGreater(result["candidate_review_groups"]["group_count"], len(result["candidate_inventory"]))
            self.assertIn(["risk_association", 1], result["candidate_review_groups"]["group_counts_by_type"])
            self.assertIn(["drug_response", 1], result["candidate_review_groups"]["group_counts_by_type"])
