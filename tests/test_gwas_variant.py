from __future__ import annotations

import json
import unittest
from unittest.mock import Mock

from tests.support.capabilities.gwas import _variant_association

from genomi.capabilities.gwas.gwas import (
    compare_gwas_variant_evidence,
)
from genomi.interfaces.presentation import present_result


class GwasCatalogVariantTests(unittest.TestCase):
    def test_invalid_identifier_blocks_the_whole_comparison_before_fetch(self) -> None:
        for invalid in ["rsINVALID", "rs0", "rs-1", "rs12a", "rs０", "rs001", " ", "123"]:
            with self.subTest(invalid=invalid):
                fetch = Mock(return_value={"_embedded": {"associations": []}})
                result = compare_gwas_variant_evidence("LDL", ["rs123", invalid], fetch_json=fetch)

                fetch.assert_not_called()
                self.assertEqual(result["status"], "invalid_rsid")
                self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
                self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
                self.assertFalse(result.get("candidate_matrix"))

    def test_canonical_identifier_is_queried_once(self) -> None:
        fetch = Mock(return_value={"_embedded": {"associations": []}})
        result = compare_gwas_variant_evidence("LDL", [" RS123 ", "rs123"], fetch_json=fetch)

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(result["query"]["variants"], ["rs123"])
        self.assertEqual(result["coverage_state"], "in_scope_empty")

    def test_compare_gwas_variant_evidence_ranks_candidate_by_trait_and_pvalue(self) -> None:
        def fake_fetch(url: str) -> dict:
            if "rs3738934" in url:
                return {
                    "_embedded": {
                        "associations": [
                            _variant_association(
                                "rs3738934",
                                "bradykinin level",
                                1e-8,
                                "rs3738934-C",
                                "KLKB1",
                                "GCST1",
                                "101",
                            ),
                            _variant_association(
                                "rs3738934",
                                "white blood cell count",
                                1e-20,
                                "rs3738934-T",
                                "KLKB1",
                                "GCST2",
                                "102",
                            ),
                        ]
                    }
                }
            if "rs7700133" in url:
                return {
                    "_embedded": {
                        "associations": [
                            _variant_association(
                                "rs7700133",
                                "bradykinin level",
                                5e-7,
                                "rs7700133-A",
                                "GENE1",
                                "GCST3",
                                "103",
                            )
                        ]
                    }
                }
            return {"_embedded": {"associations": []}}

        result = compare_gwas_variant_evidence(
            "Bradykinin",
            ["rs7700133", "rs3738934", "rs1280"],
            fetch_json=fake_fetch,
        )

        self.assertEqual(result["summary"]["variant_count"], 3)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["evidence_envelope"]["finding_state"], "evidence_present")
        self.assertEqual(result["summary"]["matched_association_count"], 2)
        self.assertEqual(result["summary"]["top_variant"], "rs3738934")
        self.assertEqual(result["summary"]["top_observed_candidate"], "rs3738934")
        self.assertEqual(result["top_observed"]["candidate_id"], "rs3738934")
        self.assertEqual(result["top_observed"]["answerability"], "direct_source_supported")
        self.assertEqual(result["top_observed"]["best_evidence_lane"], "exact_trait_match")
        self.assertEqual([row["candidate_id"] for row in result["candidate_matrix"]], ["rs3738934", "rs7700133", "rs1280"])
        view = result["evidence_view"]
        self.assertEqual(view["task_profile"]["profile_id"], "gwas_variant_prioritization")
        self.assertEqual(view["coverage_state"], "data_returned")
        self.assertNotIn("same_gene_or_locus", view["task_profile"]["preferred_evidence_lanes"])
        self.assertNotIn("pathway_plausibility", view["task_profile"]["preferred_evidence_lanes"])
        self.assertNotIn("literature_plausibility", view["task_profile"]["ranking_weights"])
        self.assertEqual(view["top_observed"]["candidate_id"], result["top_observed"]["candidate_id"])
        self.assertEqual(view["coverage"]["top_observed_candidate"], "rs3738934")
        self.assertEqual(view["candidate_matrix"], result["candidate_matrix"])
        self.assertEqual(result["unmatched_candidates"], ["rs1280"])
        self.assertEqual(result["top_association"]["study"]["disease_trait"], "bradykinin level")
        self.assertEqual(result["top_association"]["effect_alleles"], ["rs3738934-C"])
        self.assertEqual(result["top_association"]["mapped_genes"], ["KLKB1"])
        self.assertEqual(
            result["top_association"]["effect"],
            {"odds_ratio": "1.33", "beta": None, "confidence_interval": "[1.31-1.35]"},
        )
        self.assertEqual(result["top_association"]["study"]["accession"], "GCST1")
        self.assertEqual(
            result["top_association"]["finding"],
            "rs3738934 is associated with bradykinin level in GWAS Catalog; p-value 1e-8; "
            "reported effect allele(s): rs3738934-C; odds ratio 1.33.",
        )
        self.assertEqual(
            result["variant_summaries"][0]["queried_url"],
            "https://www.ebi.ac.uk/gwas/rest/api/v2/associations?rs_id=rs7700133&sort=p_value&direction=asc&size=200",
        )
        self.assertEqual(result["top_record_research_payload"]["finding"]["type"], "gwas_association")
        self.assertIn("rs3738934", result["top_record_research_payload"]["target"]["topic"])
        self.assertEqual(result["evidence_context"]["skill_contract"]["path"], "SKILL.md")

    def test_narrower_trait_containing_the_phenotype_words_is_a_nearby_match(self) -> None:
        associations = {
            "rs817": _variant_association(
                "rs817",
                "free cholesterol to total lipids in small ldl percentage",
                0.0,
                "rs817-G",
                "LPA",
                "GCST1",
                "101",
            ),
            "rs816": _variant_association(
                "rs816", "LDL cholesterol levels", 1e-12, "rs816-T", "APOE", "GCST2", "102"
            ),
        }
        associations["rs817"].update({"pvalue_mantissa": 2, "pvalue_exponent": -369})

        result = compare_gwas_variant_evidence(
            "LDL cholesterol",
            ["rs817", "rs816"],
            fetch_json=lambda url: {
                "_embedded": {"associations": [record for rsid, record in associations.items() if rsid in url]}
            },
        )

        lanes = {row["candidate_id"]: row["best_evidence_lane"] for row in result["candidate_matrix"]}
        self.assertEqual(lanes, {"rs816": "exact_trait_match", "rs817": "nearby_trait_match"})
        self.assertEqual(result["top_observed"]["candidate_id"], "rs816")
        subfraction = next(row for row in result["ranked_associations"] if row["variant"] == "rs817")
        self.assertEqual(
            subfraction["finding"],
            "rs817 is associated with free cholesterol to total lipids in small ldl percentage "
            "in GWAS Catalog; p-value 2e-369; reported effect allele(s): rs817-G; odds ratio 1.33.",
        )

    def test_heavily_studied_variant_is_read_for_the_phenotype_beyond_its_strongest_page(self) -> None:
        lipid = _variant_association("rs7412", "LDL cholesterol levels", 1e-300, "rs7412-T", "APOE", "GCST1", "101")
        alzheimer = _variant_association("rs7412", "Alzheimer disease", 4e-123, "rs7412-C", "APOE", "GCST2", "102")
        queried: list[str] = []

        def fetch(url: str) -> dict:
            queried.append(url)
            if "/efo-traits?" in url:
                return {"_embedded": {"efo_traits": [{"efo_id": "MONDO_0004975", "efo_trait": "Alzheimer disease"}]}}
            if "efo_id=MONDO_0004975" in url:
                return {"_embedded": {"associations": [alzheimer]}}
            return {"_embedded": {"associations": [lipid]}, "page": {"totalElements": 1185, "totalPages": 6}}

        result = compare_gwas_variant_evidence("Alzheimer disease", ["rs7412"], association_limit=200, fetch_json=fetch)

        base = "https://www.ebi.ac.uk/gwas/rest/api/v2"
        strongest = f"{base}/associations?rs_id=rs7412&sort=p_value&direction=asc&size=200"
        self.assertEqual(
            queried,
            [
                strongest,
                f"{base}/efo-traits?efo_trait=alzheimer%20disease&size=10",
                f"{strongest}&efo_id=MONDO_0004975&show_child_trait=true",
            ],
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["top_association"]["phenotype_match"]["matched_trait"], "alzheimer disease")
        summary = result["variant_summaries"][0]
        self.assertEqual(
            (summary["association_count"], summary["catalog_association_count"], summary["phenotype_match_count"]),
            (2, 1185, 1),
        )

    def test_variant_without_a_phenotype_match_was_read_in_full(self) -> None:
        queried: list[str] = []

        def fetch(url: str) -> dict:
            queried.append(url)
            if "/efo-traits?" in url:
                return {"_embedded": {"efo_traits": []}}
            page = url.partition("&page=")[2] or "0"
            return {
                "_embedded": {
                    "associations": [
                        _variant_association("rs1", f"height {page}", 1e-9, "rs1-A", "GENE", f"GCST{page}", page)
                    ]
                },
                "page": {"totalElements": 3, "totalPages": 3},
            }

        result = compare_gwas_variant_evidence("migraine", ["rs1"], association_limit=1, fetch_json=fetch)

        self.assertEqual([url.partition("&size=1")[2] for url in queried if "/associations?" in url], ["", "&page=1", "&page=2"])
        self.assertEqual(result["status"], "no_matching_gwas_associations")
        self.assertEqual(result["variant_summaries"][0]["association_count"], 3)

    def test_p_values_below_the_float_range_keep_their_order(self) -> None:
        def underflowed(rsid: str, exponent: int) -> dict:
            association = _variant_association(
                rsid, "LDL cholesterol levels", 0.0, f"{rsid}-A", "LPA", "GCST1", str(-exponent)
            )
            association.update({"p_value": 0.0, "pvalue_mantissa": 2, "pvalue_exponent": exponent})
            return association

        associations = {"rs810": underflowed("rs810", -400), "rs819": underflowed("rs819", -9000)}

        result = compare_gwas_variant_evidence(
            "LDL cholesterol",
            ["rs810", "rs819"],
            fetch_json=lambda url: {
                "_embedded": {"associations": [record for rsid, record in associations.items() if rsid in url]}
            },
        )

        self.assertEqual(
            [(row["candidate_id"], row["best_pvalue"]) for row in result["candidate_matrix"]],
            [("rs819", "2e-9000"), ("rs810", "2e-400")],
        )
        strength = result["candidate_matrix"][0]["support_axes"]["association_strength"]
        self.assertEqual((strength["support_level"], strength["pvalue"]), ("high", "2e-9000"))

    def test_spelled_out_lipoprotein_trait_matches_its_abbreviation(self) -> None:
        associations = {
            "rs812": _variant_association(
                "rs812", "Low density lipoprotein cholesterol levels", 3e-68, "rs812-C", "LPA", "GCST1", "1"
            ),
            "rs815": _variant_association(
                "rs815", "Non-high density lipoprotein cholesterol levels", 1e-90, "rs815-A", "APOB", "GCST2", "2"
            ),
        }

        result = compare_gwas_variant_evidence(
            "LDL cholesterol",
            ["rs812", "rs815"],
            fetch_json=lambda url: {
                "_embedded": {"associations": [record for rsid, record in associations.items() if rsid in url]}
            },
        )

        self.assertEqual(
            [(row["candidate_id"], row["best_evidence_lane"]) for row in result["candidate_matrix"]],
            [("rs812", "exact_trait_match"), ("rs815", "nearby_trait_match")],
        )

    def test_presented_result_carries_the_candidate_ranking_once(self) -> None:
        result = compare_gwas_variant_evidence(
            "bradykinin",
            ["rs3738934"],
            fetch_json=lambda _url: {
                "_embedded": {
                    "associations": [
                        _variant_association(
                            "rs3738934", "bradykinin level", 1e-8, "rs3738934-C", "KLKB1", "GCST1", "101"
                        )
                    ]
                }
            },
        )

        presented = present_result("gwas.compare_variant_associations", result)

        self.assertEqual([row["candidate_id"] for row in presented["candidate_matrix"]], ["rs3738934"])
        self.assertEqual(presented["top_observed_candidate"], "rs3738934")
        self.assertEqual(presented["agent_decision_required"], result["evidence_view"]["agent_decision_required"])
        self.assertLess(len(json.dumps(presented)), len(json.dumps(result)) // 2)

    def test_compare_gwas_variant_evidence_returns_structured_source_failure(self) -> None:
        def fake_fetch(_url: str) -> dict:
            raise json.JSONDecodeError("bad", "not json", 0)

        result = compare_gwas_variant_evidence(
            "erythritol",
            ["rs2000999", "rs6687813"],
            fetch_json=fake_fetch,
        )

        self.assertEqual(result["status"], "source_unavailable")
        self.assertEqual(result["coverage_state"], "source_unavailable")
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
        self.assertEqual(result["evidence_envelope"]["answer_readiness"], "cannot_answer_yet")
        self.assertEqual(result["summary"]["matched_association_count"], 0)
        self.assertEqual(len(result["errors"]), 2)

    def test_variant_whose_read_failed_is_not_assessed_beside_a_ranked_variant(self) -> None:
        def fetch(url: str) -> dict:
            if "rs10455872" in url:
                raise TimeoutError("The read operation timed out")
            return {
                "_embedded": {
                    "associations": [
                        _variant_association(
                            "rs3798220", "LDL cholesterol", 3e-68, "rs3798220-C", "LPA", "GCST90019512", "7"
                        )
                    ]
                }
            }

        result = compare_gwas_variant_evidence("LDL cholesterol", ["rs10455872", "rs3798220"], fetch_json=fetch)

        rows = {row["candidate_id"]: row for row in result["candidate_matrix"]}
        self.assertEqual(result["status"], "completed")
        self.assertEqual(rows["rs3798220"]["answerability"], "direct_source_supported")
        self.assertEqual(rows["rs10455872"]["answerability"], "source_unavailable")
        self.assertEqual(
            rows["rs10455872"]["why_not_selected"],
            ["GWAS Catalog could not be read for this variant, so its associations were not assessed."],
        )
        self.assertEqual(result["unmatched_candidates"], [])
        self.assertEqual(
            result["warnings"][0],
            "gwas_catalog_read_failed_for_some_variants:retry_those_variants_before_reading_them_as_unmatched",
        )
        self.assertEqual(result["errors"][0]["variant"], "rs10455872")

    def test_compare_gwas_variant_evidence_no_match_is_successful_empty_lookup(self) -> None:
        result = compare_gwas_variant_evidence(
            "erythritol",
            ["rs2000999"],
            fetch_json=lambda _url: {"_embedded": {"associations": []}},
        )

        self.assertEqual(result["status"], "no_matching_gwas_associations")
        self.assertEqual(result["coverage_state"], "in_scope_empty")
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_observed_in_consulted_scope")
        self.assertEqual(result["summary"]["matched_association_count"], 0)
        self.assertIsNone(result["top_observed"])
        self.assertEqual(result["candidate_matrix"], [])
        self.assertEqual(result["evidence_view"]["coverage"]["candidate_count"], 1)
        self.assertIsNone(result["evidence_view"]["coverage"]["top_observed_candidate"])
        self.assertEqual(result["evidence_view"]["unmatched_candidates"], ["rs2000999"])

    def test_compare_gwas_variant_evidence_ignores_low_information_numeric_token_overlap(self) -> None:
        def fake_fetch(url: str) -> dict:
            if "rs4921914" in url:
                return {
                    "_embedded": {
                        "associations": [
                            _variant_association(
                                "rs4921914",
                                "5-acetylamino-6-formylamino-3-methyluracil levels",
                                2e-54,
                                "rs4921914-A",
                                "NAT2",
                                "GCST4",
                                "104",
                            )
                        ]
                    }
                }
            return {"_embedded": {"associations": []}}

        result = compare_gwas_variant_evidence(
            "5-Hydroxy-L-tryptophan",
            ["rs2160860", "rs4921914"],
            fetch_json=fake_fetch,
        )

        self.assertEqual(result["status"], "no_matching_gwas_associations")
        self.assertEqual(result["summary"]["matched_association_count"], 0)
        self.assertIsNone(result["top_observed"])
        self.assertEqual(result["unmatched_candidates"], ["rs2160860", "rs4921914"])

    def test_compare_gwas_variant_evidence_exact_trait_match_beats_lower_pvalue_nearby_trait(self) -> None:
        def fake_fetch(url: str) -> dict:
            if "rs811" in url:
                return {
                    "_embedded": {
                        "associations": [
                            _variant_association(
                                "rs811",
                                "D-glucose levels",
                                1e-8,
                                "rs811-A",
                                "GENE1",
                                "GCST5",
                                "105",
                            )
                        ]
                    }
                }
            if "rs814" in url:
                return {
                    "_embedded": {
                        "associations": [
                            _variant_association(
                                "rs814",
                                "fasting insulin and glucose metabolism",
                                1e-100,
                                "rs814-G",
                                "GENE2",
                                "GCST6",
                                "106",
                            )
                        ]
                    }
                }
            return {"_embedded": {"associations": []}}

        result = compare_gwas_variant_evidence(
            "D-glucose",
            ["rs814", "rs811"],
            fetch_json=fake_fetch,
        )

        self.assertEqual(result["top_observed"]["candidate_id"], "rs811")
        self.assertEqual(result["top_observed"]["best_evidence_lane"], "exact_trait_match")
        nearby = next(row for row in result["candidate_matrix"] if row["candidate_id"] == "rs814")
        self.assertIn("weaker than selected lane", nearby["why_not_selected"][0])

    def test_compare_gwas_variant_evidence_matches_hyphenated_metabolite_terms(self) -> None:
        def fake_fetch(url: str) -> dict:
            if "rs2160860" in url:
                return {
                    "_embedded": {
                        "associations": [
                            _variant_association(
                                "rs2160860",
                                "X-12100--hydroxytryptophan levels",
                                7e-11,
                                "rs2160860-T",
                                "GENE1",
                                "GCST7",
                                "107",
                            )
                        ]
                    }
                }
            if "rs4921914" in url:
                return {
                    "_embedded": {
                        "associations": [
                            _variant_association(
                                "rs4921914",
                                "5-acetylamino-6-formylamino-3-methyluracil levels",
                                2e-54,
                                "rs4921914-A",
                                "NAT2",
                                "GCST8",
                                "108",
                            )
                        ]
                    }
                }
            return {"_embedded": {"associations": []}}

        result = compare_gwas_variant_evidence(
            "5-Hydroxy-L-tryptophan",
            ["rs4921914", "rs2160860"],
            fetch_json=fake_fetch,
        )

        self.assertEqual(result["top_observed"]["candidate_id"], "rs2160860")
        self.assertEqual(result["top_observed"]["best_evidence_lane"], "exact_trait_match")

    def test_compare_gwas_variant_evidence_treats_measurement_and_levels_as_trait_qualifiers(self) -> None:
        def fake_fetch(url: str) -> dict:
            if "rs818" in url:
                return {
                    "_embedded": {
                        "associations": [
                            _variant_association(
                                "rs818",
                                "high density lipoprotein cholesterol (HDLC, mean, inv-norm transformed)",
                                3e-43,
                                "rs818-A",
                                "GENE1",
                                "GCST9",
                                "109",
                            )
                        ]
                    }
                }
            if "rs813" in url:
                return {
                    "_embedded": {
                        "associations": [
                            _variant_association(
                                "rs813",
                                "high density lipoprotein cholesterol levels",
                                2e-9,
                                "rs813-C",
                                "GENE2",
                                "GCST10",
                                "110",
                            )
                        ]
                    }
                }
            return {"_embedded": {"associations": []}}

        result = compare_gwas_variant_evidence(
            "high density lipoprotein cholesterol measurement",
            ["rs818", "rs813"],
            fetch_json=fake_fetch,
        )

        self.assertEqual(result["top_observed"]["candidate_id"], "rs813")
        self.assertEqual(result["top_observed"]["best_evidence_lane"], "exact_trait_match")
        transformed = next(row for row in result["candidate_matrix"] if row["candidate_id"] == "rs818")
        self.assertEqual(transformed["best_evidence_lane"], "nearby_trait_match")

    def test_compare_gwas_variant_evidence_uses_host_semantic_trait_hint(self) -> None:
        def fake_fetch(url: str) -> dict:
            if "rs429358" in url:
                return {
                    "_embedded": {
                        "associations": [
                            _variant_association("rs429358", "Alzheimer disease", 1e-10, "rs429358-C", "APOE", "GCSTAD", "201")
                        ]
                    }
                }
            return {"_embedded": {"associations": []}}

        result = compare_gwas_variant_evidence(
            "memory risk",
            ["rs429358"],
            fetch_json=fake_fetch,
            semantic_context={
                "raw_query": "What does my DNA say about Alzheimer's risk?",
                "host_expansions": ["Alzheimer disease"],
                "host_entities": [{"text": "Alzheimer disease", "type": "trait_or_condition"}],
            },
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["top_observed"]["candidate_id"], "rs429358")
        accepted = {item["text"] for item in result["semantic_context"]["term_matches"]}
        self.assertIn("Alzheimer disease", accepted)


if __name__ == "__main__":
    unittest.main()
