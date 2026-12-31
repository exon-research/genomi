from __future__ import annotations

import unittest

from tests.support.capabilities.candidates import compare_candidate_payload

from genomi.capabilities.phenotype.gene_identification import retrieve_trait_gene_records
from genomi.capabilities.phenotype.targets import (
    compare_target_gene_evidence,
    retrieve_disease_clinical_drug_targets,
)
from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation


def _candidate_row(drug: str, stage: str, gene: str) -> dict:
    return {
        "maxClinicalStage": stage,
        "drug": {
            "id": f"CHEMBL-{drug}",
            "name": drug,
            "mechanismsOfAction": {
                "rows": [
                    {
                        "mechanismOfAction": f"{gene} inhibitor",
                        "actionType": "INHIBITOR",
                        "targetName": gene,
                        "targets": [{"id": f"ENSG-{gene}", "approvedSymbol": gene, "approvedName": gene}],
                        "references": [],
                    }
                ]
            },
        },
        "clinicalReports": [],
    }


class DrugTargetEvidenceComparisonTests(unittest.TestCase):
    def test_mixed_search_hits_keep_usable_disease_records_and_report_incomplete_coverage(self) -> None:
        valid = {"id": "EFO_1", "name": "height"}
        broken = {"id": "EFO_2", "name": None}

        def fetch(query, variables):
            if "DiseaseSearch" in query:
                return {"data": {"search": {"hits": hits}}}
            if "AssociatedTargets" in query:
                rows = [{"score": 0.92, "target": {"approvedSymbol": "GENEA"}}]
                return {"data": {"disease": {"id": "EFO_1", "name": "  ", "associatedTargets": {"rows": rows}}}}
            rows = [_candidate_row("example", "PHASE_3", "GENEB")]
            return {"data": {"disease": {"id": "EFO_1", "drugAndClinicalCandidates": {"rows": rows}}}}

        for hits in ([valid, broken], [broken, valid], [broken]):
            with self.subTest(hits=hits):
                clinical = retrieve_disease_clinical_drug_targets(disease="height", fetch_opentargets_graphql=fetch)
                trait = retrieve_trait_gene_records(trait="height", fetch_opentargets_graphql=fetch)
                for result in (clinical, trait):
                    self.assertTrue(result["source_coverage"]["sources_consulted_but_unavailable"])
                    if valid in hits:
                        self.assertEqual(result["coverage_state"], "data_returned")
                    else:
                        self.assertEqual(result["status"], "source_unavailable")
                if valid in hits:
                    self.assertEqual([row["gene"] for row in clinical["targets"]], ["GENEB"])
                    self.assertEqual({row["gene"] for row in trait["gene_records"]}, {"GENEA", "GENEB"})

    def test_one_failed_association_keeps_other_records_and_independent_clinical_lookups(self) -> None:
        def fetch(query, variables):
            if "DiseaseSearch" in query:
                return {"data": {"search": {"hits": [
                    {"id": "EFO_1", "name": "height"}, {"id": "EFO_2", "name": "height"},
                ]}}}
            if "AssociatedTargets" in query:
                if variables["efoId"] == "EFO_2":
                    return {"data": {"disease": None}}
                rows = [{"score": 0.92, "target": {"approvedSymbol": "GENEA"}}]
                return {"data": {"disease": {"id": "EFO_1", "associatedTargets": {"rows": rows}}}}
            disease_id = variables["diseaseId"]
            rows = [_candidate_row("example", "PHASE_3", "GENEB")] if disease_id == "EFO_2" else []
            return {"data": {"disease": {"id": disease_id, "drugAndClinicalCandidates": {"rows": rows}}}}

        result = retrieve_trait_gene_records(trait="height", fetch_opentargets_graphql=fetch)
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual({row["gene"] for row in result["gene_records"]}, {"GENEA", "GENEB"})
        self.assertEqual(result["coverage"]["native_retrieval"]["record_count"], 1)
        self.assertEqual(result["coverage"]["clinical_drug_target_retrieval"]["record_count"], 1)
        failure, = result["source_coverage"]["sources_consulted_but_unavailable"]
        self.assertIn("EFO_2", failure["error"])

    def test_trait_match_describes_the_search_label_and_records_keep_the_detail_label(self) -> None:
        def fetch(query: str, variables: dict) -> dict:
            if "DiseaseSearch" in query:
                return {"data": {"search": {"hits": [{"id": "EFO_1", "name": "height"}]}}}
            return {"data": {"disease": {
                "id": "EFO_1",
                "name": "standing height",
                "drugAndClinicalCandidates": {"rows": [_candidate_row("example", "PHASE_3", "GENEA")]},
            }}}

        result = retrieve_disease_clinical_drug_targets(disease="height", fetch_opentargets_graphql=fetch)
        hit = result["disease_hits"][0]
        self.assertEqual((hit["name"], hit["trait_match"]), ("height", "exact_trait_match"))
        self.assertEqual(result["source_records"][0]["indication"], "standing height")

    def test_unknown_disease_id_has_no_resolved_hit(self) -> None:
        result = retrieve_disease_clinical_drug_targets(
            disease_id="EFO_1", fetch_opentargets_graphql=lambda *_: {"data": {"disease": None}},
        )
        self.assertEqual(result["status"], "disease_not_found")
        self.assertEqual(result["coverage"]["disease_hits"], 0)

    def test_unusable_source_responses_cannot_establish_empty_coverage(self) -> None:
        for data in (
            {"search": None},
            {"disease": {"id": "EFO_2", "drugAndClinicalCandidates": {"rows": []}}},
            {"disease": {"id": "EFO_1", "drugAndClinicalCandidates": None}},
            {"disease": {"id": "EFO_1", "drugAndClinicalCandidates": {"rows": None}}},
            {"disease": {"id": "EFO_1", "drugAndClinicalCandidates": {"count": 1, "rows": []}}},
        ):
            with self.subTest(data=data):
                result = retrieve_disease_clinical_drug_targets(
                    disease="height", disease_id="EFO_1" if "disease" in data else None,
                    fetch_opentargets_graphql=lambda *_: {"data": data},
                )
                self.assertEqual(result["status"], "source_unavailable")
                self.assertEqual(result["coverage_state"], "out_of_scope_for_input")

    def test_limit_keeps_the_most_advanced_targets_and_counts_the_rest(self) -> None:
        rows = [
            _candidate_row("early", "PHASE_2", "GENEA"),
            _candidate_row("mid", "PHASE_3", "GENEB"),
            _candidate_row("approved", "APPROVAL", "GENEC"),
        ]

        def fake_fetch(query: str, variables: dict) -> dict:
            if "DiseaseSearch" in query:
                return {"data": {"search": {"hits": [{"id": "MONDO_0004979", "name": "asthma", "entity": "disease", "score": 9.0}]}}}
            return {"data": {"disease": {"name": "asthma", "drugAndClinicalCandidates": {"count": 3, "rows": rows}}}}

        result = retrieve_disease_clinical_drug_targets(disease="asthma", limit=2, fetch_opentargets_graphql=fake_fetch)

        self.assertEqual([target["gene"] for target in result["targets"]], ["GENEC", "GENEB"])
        self.assertEqual([record["gene"] for record in result["source_records"]], ["GENEC", "GENEB"])
        self.assertEqual(result["coverage"]["targets_available"], 3)
        self.assertEqual(result["coverage"]["source_records_available"], 3)
        self.assertEqual(result["disease_hits"][0]["trait_match"], "exact_trait_match")

    def test_open_targets_stage_names_rank_approved_drugs_above_trials(self) -> None:
        rows = [
            _candidate_row("trial", "PHASE_2_3", "GENEA"),
            _candidate_row("filed", "PREAPPROVAL", "GENEB"),
            _candidate_row("marketed", "APPROVAL", "GENEC"),
            _candidate_row("early", "IND", "GENED"),
        ]

        def fake_fetch(query: str, variables: dict) -> dict:
            if "DiseaseSearch" in query:
                return {"data": {"search": {"hits": [{"id": "MONDO_0004979", "name": "asthma", "entity": "disease", "score": 9.0}]}}}
            return {"data": {"disease": {"name": "asthma", "drugAndClinicalCandidates": {"count": 4, "rows": rows}}}}

        result = retrieve_disease_clinical_drug_targets(disease="asthma", fetch_opentargets_graphql=fake_fetch)

        self.assertEqual(
            [(target["gene"], target["max_clinical_stage"]) for target in result["targets"]],
            [("GENEC", "APPROVAL"), ("GENEB", "PREAPPROVAL"), ("GENEA", "PHASE_2_3")],
        )

    def test_unrecognised_minimum_stage_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "minimum_clinical_stage must be one of"):
            retrieve_disease_clinical_drug_targets(
                disease="asthma", minimum_clinical_stage="late", fetch_opentargets_graphql=lambda query, variables: {}
            )

    def test_retrieve_disease_clinical_drug_targets_from_opentargets(self) -> None:
        calls = []

        def fake_fetch(query: str, variables: dict) -> dict:
            calls.append(variables)
            if "DiseaseSearch" in query:
                return {
                    "data": {
                        "search": {
                            "hits": [
                                {"id": "MONDO_0004979", "name": "asthma", "entity": "disease", "score": 10.0}
                            ]
                        }
                    }
                }
            return {
                "data": {
                    "disease": {
                        "id": "MONDO_0004979",
                        "name": "asthma",
                        "drugAndClinicalCandidates": {
                            "count": 2,
                            "rows": [
                                {
                                    "id": "candidate-1",
                                    "maxClinicalStage": "PHASE_3",
                                    "drug": {
                                        "id": "CHEMBL1",
                                        "name": "Example beta agonist",
                                        "drugType": "Small molecule",
                                        "maximumClinicalStage": "PHASE_3",
                                        "mechanismsOfAction": {
                                            "rows": [
                                                {
                                                    "mechanismOfAction": "Beta-2 adrenergic receptor agonist",
                                                    "actionType": "AGONIST",
                                                    "targetName": "Beta-2 adrenergic receptor",
                                                    "targets": [
                                                        {
                                                            "id": "ENSG00000169252",
                                                            "approvedSymbol": "ADRB2",
                                                            "approvedName": "adrenoceptor beta 2",
                                                        }
                                                    ],
                                                    "references": [
                                                        {"source": "ChEMBL", "ids": ["CHEMBL1"], "urls": ["https://example.test/chembl"]}
                                                    ],
                                                }
                                            ]
                                        },
                                    },
                                    "clinicalReports": [
                                        {
                                            "source": "AACT",
                                            "clinicalStage": "PHASE_3",
                                            "trialOverallStatus": "COMPLETED",
                                            "url": "https://clinicaltrials.gov/study/NCT1",
                                            "title": "Example asthma trial",
                                        }
                                    ],
                                },
                                {
                                    "id": "candidate-2",
                                    "maxClinicalStage": "PHASE_1",
                                    "drug": {
                                        "id": "CHEMBL2",
                                        "name": "Early exploratory drug",
                                        "mechanismsOfAction": {
                                            "rows": [
                                                {
                                                    "mechanismOfAction": "Early target",
                                                    "actionType": "INHIBITOR",
                                                    "targetName": "Early target",
                                                    "targets": [{"id": "ENSG0", "approvedSymbol": "GENE1", "approvedName": "gene 1"}],
                                                    "references": [],
                                                }
                                            ]
                                        },
                                    },
                                    "clinicalReports": [],
                                },
                            ],
                        },
                    }
                }
            }

        result = retrieve_disease_clinical_drug_targets(
            disease="asthma",
            genes=["ADRB2", "GENE1"],
            fetch_opentargets_graphql=fake_fetch,
            minimum_clinical_stage="PHASE_2",
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual([target["gene"] for target in result["targets"]], ["ADRB2"])
        self.assertTrue(result["targets"][0]["candidate_match"])
        self.assertEqual(result["targets"][0]["max_clinical_stage"], "PHASE_3")
        self.assertEqual(result["source_records"][0]["verified_fields"]["genes"], ["ADRB2"])
        self.assertTrue(calls)

        # The retrieved records go straight into the comparison and verify from
        # the source finding each one states.
        drug = result["source_records"][0]["drug"]
        compared = compare_target_gene_evidence(
            ["ADRB2", "GENE1"], drug=drug, source_records=result["source_records"], search_stored_research=False
        )
        top = compared["top_observed"]
        self.assertEqual(top["candidate_id"], "ADRB2")
        self.assertEqual(top["supporting_evidence"][0]["verification_status"], "verified")
        self.assertEqual(top["supporting_evidence"][0]["source"], "opentargets")

    def test_disease_term_matches_require_a_source_label(self) -> None:
        context = {"raw_query": "example", "host_expansions": ["requested label", "source label"]}

        def unavailable(query: str, variables: dict) -> dict:
            raise TimeoutError

        def missing(query: str, variables: dict) -> dict:
            return {"data": {"search": {"hits": []}}}

        def resolved(query: str, variables: dict) -> dict:
            if "DiseaseSearch" in query:
                return {"data": {"search": {"hits": [{"id": "EFO_1", "name": "source label"}]}}}
            return {"data": {"disease": {"name": "source label", "drugAndClinicalCandidates": {"count": 0, "rows": []}}}}

        for fetch, disease_id, status, hits in (
            (unavailable, None, "source_unavailable", []),
            (missing, None, "disease_not_found", []),
            (resolved, None, "no_clinical_drug_targets", ["source label"]),
            (resolved, "EFO_1", "no_clinical_drug_targets", ["source label"]),
        ):
            with self.subTest(status=status, disease_id=disease_id):
                result = retrieve_disease_clinical_drug_targets(
                    disease="requested label", disease_id=disease_id, semantic_context=context, fetch_opentargets_graphql=fetch,
                )
                self.assertEqual(result["status"], status)
                self.assertEqual(result["query"]["disease"], "requested label")
                self.assertEqual([m["text"] for m in result["semantic_context"]["term_matches"]], hits)
                self.assertEqual([item["name"] for item in result["disease_hits"]], hits)
                self.assertIn("requested label", [m["text"] for m in result["semantic_context"]["term_misses"]])

    def test_retrieve_disease_clinical_drug_targets_returns_clean_empty(self) -> None:
        def fake_fetch(query: str, variables: dict) -> dict:
            if "DiseaseSearch" in query:
                return {
                    "data": {
                        "search": {
                            "hits": [
                                {"id": "MONDO_1", "name": "condition", "entity": "disease", "score": 10.0}
                            ]
                        }
                    }
                }
            return {
                "data": {
                    "disease": {
                        "id": "MONDO_1",
                        "name": "condition",
                        "drugAndClinicalCandidates": {"count": 0, "rows": []},
                    }
                }
            }

        result = retrieve_disease_clinical_drug_targets(
            disease="condition",
            fetch_opentargets_graphql=fake_fetch,
        )

        self.assertEqual(result["status"], "no_clinical_drug_targets")
        self.assertEqual(result["coverage_state"], "in_scope_empty")
        self.assertEqual(result["targets"], [])
        self.assertEqual(result["source_records"], [])
        self.assertIn("Open Targets Platform disease drug and clinical candidates", result["source_coverage"]["sources_consulted_and_empty"])

    def test_retrieve_disease_clinical_drug_targets_gene_membership_projection(self) -> None:
        def fake_fetch(query: str, variables: dict) -> dict:
            if "DiseaseSearch" in query:
                return {
                    "data": {
                        "search": {
                            "hits": [
                                {"id": "MONDO_0004979", "name": "asthma", "entity": "disease", "score": 10.0}
                            ]
                        }
                    }
                }
            return {
                "data": {
                    "disease": {
                        "id": "MONDO_0004979",
                        "name": "asthma",
                        "drugAndClinicalCandidates": {
                            "count": 2,
                            "rows": [
                                {
                                    "id": "candidate-1",
                                    "maxClinicalStage": "PHASE_3",
                                    "drug": {
                                        "id": "CHEMBL1",
                                        "name": "Example beta agonist",
                                        "drugType": "Small molecule",
                                        "mechanismsOfAction": {
                                            "rows": [
                                                {
                                                    "mechanismOfAction": "Beta-2 adrenergic receptor agonist",
                                                    "actionType": "AGONIST",
                                                    "targetName": "Beta-2 adrenergic receptor",
                                                    "targets": [
                                                        {
                                                            "id": "ENSG00000169252",
                                                            "approvedSymbol": "ADRB2",
                                                            "approvedName": "adrenoceptor beta 2",
                                                        }
                                                    ],
                                                    "references": [],
                                                }
                                            ]
                                        },
                                    },
                                    "clinicalReports": [],
                                },
                                {
                                    "id": "candidate-2",
                                    "maxClinicalStage": "PHASE_2",
                                    "drug": {
                                        "id": "CHEMBL2",
                                        "name": "Example target modulator",
                                        "drugType": "Small molecule",
                                        "mechanismsOfAction": {
                                            "rows": [
                                                {
                                                    "mechanismOfAction": "GENE1 modulation",
                                                    "actionType": "MODULATOR",
                                                    "targetName": "gene 1",
                                                    "targets": [
                                                        {
                                                            "id": "ENSG0",
                                                            "approvedSymbol": "GENE1",
                                                            "approvedName": "gene 1",
                                                        }
                                                    ],
                                                    "references": [],
                                                }
                                            ]
                                        },
                                    },
                                    "clinicalReports": [],
                                }
                            ],
                        },
                    }
                }
            }

        result = retrieve_disease_clinical_drug_targets(
            disease="asthma",
            genes=["ADRB2", "GENE1"],
            mode="gene_membership",
            limit=1,
            fetch_opentargets_graphql=fake_fetch,
        )

        self.assertEqual(result["mode"], "gene_membership")
        self.assertEqual(result["coverage"]["raw_clinical_candidate_count"], 2)
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["gene_membership"][0]["gene_symbol"], "ADRB2")
        self.assertTrue(result["gene_membership"][0]["is_clinical_target"])
        self.assertEqual(result["gene_membership"][0]["highest_phase"], "PHASE_3")
        self.assertEqual(result["gene_membership"][0]["evidence_record_count"], 1)
        self.assertEqual(result["gene_membership"][0]["evidence_record_count"], 1)
        self.assertEqual(result["gene_membership"][1]["gene_symbol"], "GENE1")
        self.assertTrue(result["gene_membership"][1]["is_clinical_target"])
        self.assertEqual(result["gene_membership"][1]["highest_phase"], "PHASE_2")
        self.assertEqual(result["gene_membership"][1]["evidence_record_count"], 1)
        self.assertEqual(len(result["source_records"]), 1)

    def test_compare_drug_target_without_source_records_is_not_assessed(self) -> None:
        result = compare_target_gene_evidence(
            drug_class="beta agonist",
            genes=["ADRB2", "IL13"],
            search_stored_research=False,
        )

        self.assertEqual(result["status"], "source_records_required")
        self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertEqual(envelope["guidance"], ["source_records_required:supply_or_retrieve_source_records_before_comparing"])
        self.assertEqual(result["unmatched_candidates"], ["ADRB2", "IL13"])
        self.assertEqual(envelope["next_actions"][0]["operation"], "research.list_sources")

    def test_drug_target_comparison_without_records_presents_what_to_review_and_record(self) -> None:
        result = call_operation(
            "phenotype.compare_drug_target_evidence",
            {"drug_class": "beta agonist", "genes": ["ADRB2", "IL13"], "search_stored_research": False},
        )

        presented = present_result("phenotype.compare_drug_target_evidence", result)

        self.assertEqual(presented["status"], "source_records_required")
        self.assertEqual(
            presented["evidence_envelope"]["next_actions"][0],
            {
                "operation": "research.list_sources",
                "params": {"target_type": "gene"},
                "reason": "identify drug-target and mechanism sources to review",
            },
        )
        source_result = presented["source_result"]
        self.assertEqual(
            [template["target"] for template in source_result["record_research_templates"]],
            [{"type": "gene", "gene": "ADRB2"}, {"type": "gene", "gene": "IL13"}],
        )
        self.assertEqual(source_result["source_review_plan"]["source_order"][0]["source_id"], "chembl")

    def test_compare_drug_target_prefers_direct_mechanism_source(self) -> None:
        result = compare_target_gene_evidence(
            drug_class="beta agonist",
            indication="cancer",
            genes=["IL13", "ADRB2"],
            search_stored_research=False,
            source_records=[
                {
                    "record_id": "chembl-tubb",
                    "source_id": "chembl",
                    "source_type": "drug mechanism target",
                    "source_title": "ChEMBL beta agonist mechanism",
                    "source_url": "https://example.test/chembl/tubb",
                    "finding": "Beta agonist source supports ADRB2 as a receptor target.",
                    "verified_fields": {
                        "genes": ["ADRB2"],
                        "drug_classes": ["beta agonist"],
                        "target_relationships": ["drug target"],
                    },
                    "support_spans": [
                        {
                            "field": "gene",
                            "value": "ADRB2",
                            "source_text": "Beta agonist source supports ADRB2 as a receptor target.",
                        },
                        {
                            "field": "drug_class",
                            "value": "beta agonist",
                            "source_text": "Beta agonist source supports ADRB2 as a receptor target.",
                        },
                    ],
                },
                {
                    "record_id": "ot-vegfa",
                    "source_id": "opentargets",
                    "source_type": "target disease association",
                    "source_title": "Open Targets IL13 cancer",
                    "source_url": "https://example.test/opentargets/vegfa",
                    "finding": "IL13 has target-disease association context in cancer.",
                    "verified_fields": {
                        "genes": ["IL13"],
                        "indications": ["cancer"],
                        "target_relationships": ["target disease association"],
                    },
                },
            ],
        )

        self.assertEqual(result["status"], "direct_source_supported")
        self.assertEqual(result["top_observed"]["candidate_id"], "ADRB2")
        self.assertEqual(result["top_observed"]["best_evidence_lane"], "direct_source_match")
        vegfa = next(row for row in result["candidate_matrix"] if row["candidate_id"] == "IL13")
        self.assertEqual(vegfa["best_source_family"], "association_source")
        self.assertNotEqual(vegfa["answerability"], "direct_source_supported")

    def test_compare_drug_target_uses_host_semantic_drug_class_hint(self) -> None:
        result = compare_target_gene_evidence(
            indication="asthma",
            genes=["ADRB2"],
            search_stored_research=False,
            semantic_context={
                "raw_query": "Which gene matters for an inhaler?",
                "host_expansions": ["beta agonist"],
                "host_entities": [{"text": "beta agonist", "type": "drug_class"}],
            },
            source_records=[
                {
                    "record_id": "chembl-adrb2",
                    "source_id": "chembl",
                    "source_type": "drug mechanism target",
                    "source_title": "ChEMBL beta agonist mechanism",
                    "finding": "Beta agonist source supports ADRB2 as a receptor target.",
                    "verified_fields": {
                        "genes": ["ADRB2"],
                        "drug_classes": ["beta agonist"],
                        "target_relationships": ["drug target"],
                    },
                }
            ],
        )

        self.assertEqual(result["top_observed"]["candidate_id"], "ADRB2")
        accepted = {item["text"] for item in result["semantic_context"]["term_matches"]}
        self.assertIn("beta agonist", accepted)

    def test_association_only_source_does_not_recommend_identifier(self) -> None:
        result = compare_target_gene_evidence(
            drug_class="bronchodilator",
            indication="asthma",
            genes=["ADRB2"],
            search_stored_research=False,
            source_records=[
                {
                    "record_id": "ot-adrb2",
                    "source_id": "opentargets",
                    "source_type": "target disease association",
                    "source_title": "Open Targets ADRB2 asthma",
                    "source_url": "https://example.test/opentargets/adrb2",
                    "finding": "ADRB2 has target-disease association evidence for asthma.",
                    "verified_fields": {
                        "genes": ["ADRB2"],
                        "indications": ["asthma"],
                        "target_relationships": ["target disease association"],
                    },
                }
            ],
        )

        self.assertEqual(result["top_observed"]["candidate_id"], "ADRB2")
        self.assertEqual(result["top_observed"]["best_source_family"], "association_source")
        self.assertIn("association_only_source_records:capped_below_direct_drug_target_evidence", result["warnings"])

    def test_target_rejects_indication_only_context(self) -> None:
        with self.assertRaisesRegex(ValueError, "requires drug, drug_class, or mechanism"):
            compare_target_gene_evidence(
                indication="asthma",
                genes=["ADRB2"],
                search_stored_research=False,
                source_records=[],
            )

    def test_cross_source_gene_comparator_reports_no_matching_panels(self) -> None:
        result = compare_candidate_payload({
                "drug": "example drug",
                "genes": ["GENE1"],
                "search_stored_research": False,
                "source_records": [],
            })

        self.assertEqual(result["status"], "no_matching_evidence_panels")
        self.assertNotIn("answer", result)
        self.assertIn("evidence_panels", result)
        self.assertIn("candidate_evidence_matrix", result)

    def test_drug_target_operation_returns_source_specific_answer_and_evidence(self) -> None:
        result = call_operation(
            "phenotype.compare_drug_target_evidence",
            {
                "drug_class": "beta agonist",
                "genes": ["IL13", "ADRB2"],
                "search_stored_research": False,
                "source_records": [
                    {
                        "record_id": "chembl-tubb",
                        "source_id": "chembl",
                        "source_type": "drug mechanism target",
                        "source_title": "ChEMBL beta agonist mechanism",
                        "source_url": "https://example.test/chembl/tubb",
                        "finding": "Beta agonist source supports ADRB2 as a receptor target.",
                        "verified_fields": {
                            "genes": ["ADRB2"],
                            "drug_classes": ["beta agonist"],
                            "target_relationships": ["drug target"],
                        },
                        "support_spans": [
                            {
                                "field": "gene",
                                "value": "ADRB2",
                                "source_text": "Beta agonist source supports ADRB2 as a receptor target.",
                            }
                        ],
                    }
                ],
            },
        )

        self.assertNotIn("answer", result)
        self.assertEqual(result["top_observed_candidate"], "ADRB2")
        self.assertEqual(result["source_prior"], "drug_target_mechanism")
        self.assertEqual(result["ranking"][0]["candidate"], "ADRB2")
        self.assertEqual(result["evidence_records"][0]["candidate"], "ADRB2")


if __name__ == "__main__":
    unittest.main()
