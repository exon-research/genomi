from __future__ import annotations

import csv
from pathlib import Path
from unittest import mock

from genomi.capabilities.prs import pgs_catalog as prs_pgs_catalog
from genomi.operations import OperationError, call_operation, list_operations
from genomi.interfaces.presentation import present_result
from genomi.runtime import context as runtime_context
from genomi.runtime.libraries import manager as library_manager

from tests.support.capabilities.prs_contract import PolygenicScoreTestBase


class PolygenicScoreDiscoveryTests(PolygenicScoreTestBase):
    def test_public_tools_do_not_require_personal_approval(self) -> None:
        source_context = call_operation("prs.build_source_context")
        imported = call_operation("prs.list_imported_scores")

        self.assertEqual(source_context["status"], "completed")
        self.assertIn("raw weighted score", " ".join(source_context["method_boundaries"]["does"]).lower())
        self.assertEqual(imported["status"], "completed")
        self.assertEqual(imported["score_count"], 0)

    def test_local_identifiers_do_not_initiate_catalog_requests(self) -> None:
        with mock.patch.object(prs_pgs_catalog, "_fetch_json") as request:
            for op in ("prs.fetch_score_metadata", "prs.search_scores", "prs.import_scoring_file"):
                with self.subTest(operation=op):
                    result = call_operation(op, {"pgs_id": "LOCAL_STUDY"})
                    self.assertEqual(result["status"], "invalid_params")
            request.assert_not_called()
        self.assertTrue(prs_pgs_catalog.is_catalog_id(prs_pgs_catalog.normalize_pgs_id("13")))

    def test_score_metadata_names_each_source_field_once(self) -> None:
        source = {
            "id": "PGS000013",
            "name": "GPS_CAD",
            "trait_reported": "Coronary artery disease",
            "method_name": "LDpred",
            "method_params": "rho=0.001",
            "genome_build": "hg19",
            "variants_number": 6630150,
            "license": "PGS Catalog terms",
            "publication": {"id": "PGP000006", "PMID": 30104762},
            "samples_variants": [
                {
                    "sample_number": 184305,
                    "sample_cases": None,
                    "ancestry_broad": "European",
                    "cohorts": [
                        {"name_short": "ARIC", "name_full": "Atherosclerosis Risk in Communities Study", "name_others": None},
                        {"name_short": "WTCCC", "name_full": "Wellcome Trust Case Control Consortium", "name_others": None},
                        *({"name_short": f"COHORT{index}", "name_full": f"Cohort {index}"} for index in range(40)),
                    ],
                }
            ],
        }
        with mock.patch.object(prs_pgs_catalog, "_fetch_json", return_value=source):
            result = call_operation("prs.fetch_score_metadata", {"pgs_id": "PGS000013"})

        self.assertEqual(result["evidence_envelope"]["answer_readiness"], "cannot_answer_yet")
        self.assertEqual(result["metadata"]["development_method"], "LDpred")
        self.assertEqual(result["metadata"]["development_details"], "rho=0.001")
        self.assertEqual(result["metadata"]["license_terms"], "PGS Catalog terms")
        self.assertEqual(result["metadata"]["publication"]["pmid"], 30104762)
        self.assertEqual(
            result["metadata"]["ancestry_distribution"]["development"],
            [
                {
                    "sample_number": 184305,
                    "ancestry_broad": "European",
                    "cohorts": ["ARIC", "WTCCC", *(f"COHORT{index}" for index in range(40))],
                }
            ],
        )
        presented = present_result("prs.fetch_score_metadata", result)
        self.assertEqual(
            presented["metadata"]["ancestry_distribution"]["development"][0]["cohorts"],
            result["metadata"]["ancestry_distribution"]["development"][0]["cohorts"],
        )

    def test_search_scores_uses_host_semantic_terms_without_hardcoded_synonyms(self) -> None:
        rows = [
            self._pgs_metadata_row(
                pgs_id="PGS001987",
                name="portability-PLR_M_less_hair",
                reported_trait="Hair/balding pattern",
                mapped_trait_labels="balding measurement",
                mapped_trait_ids="EFO_0007825",
                variant_count="23692",
            ),
            self._pgs_metadata_row(
                pgs_id="PGS900010",
                name="lipids-ldl",
                reported_trait="LDL cholesterol",
                mapped_trait_labels="low density lipoprotein cholesterol measurement",
                mapped_trait_ids="EFO_0004611",
            ),
            self._pgs_metadata_row(
                pgs_id="PGS900011",
                name="hair-color",
                reported_trait="Hair color",
                mapped_trait_labels="hair color measurement",
                mapped_trait_ids="EFO_0007824",
            ),
        ]

        with mock.patch.object(prs_pgs_catalog, "_fetch_score_metadata_rows", return_value=rows):
            result = call_operation(
                "prs.search_scores",
                {
                    "query": "will I go bald",
                    "limit": 3,
                    "semantic_context": {
                        "raw_query": "will I go bald",
                        "host_expansions": ["male pattern baldness", "androgenetic alopecia", "hair loss"],
                        "host_entities": [
                            {"text": "androgenetic alopecia", "type": "trait_or_condition"}
                        ],
                    },
                },
            )

        self.assertEqual(result["status"], "completed")
        self.assertIn(result["retrieval"]["model"], {"hybrid_bm25_rrf_v1", "persistent_sqlite_fts5_bm25_rrf_v1"})
        self.assertFalse(result["retrieval"]["semantic_query_model"]["hardcoded_synonyms"])
        self.assertEqual(result["results"][0]["pgs_id"], "PGS001987")
        self.assertEqual(result["results"][0]["mapped_trait_ids"], "EFO_0007825")
        semantic_context = result["semantic_context"]
        self.assertEqual(
            {
                "raw_query",
                "host_expansions",
                "host_entities",
                "term_matches",
                "term_misses",
                "ignored_hints",
                "retrieval_streams",
                "retrieval_boundary",
            },
            set(semantic_context),
        )
        matches = {item["text"] for item in semantic_context["term_matches"]}
        misses = {item["text"] for item in semantic_context["term_misses"]}
        self.assertIn("male pattern baldness", matches)
        self.assertIn("androgenetic alopecia", misses)
        self.assertTrue(all(item["status"] == "hit" for item in semantic_context["term_matches"]))
        self.assertTrue(all(item["status"] in {"miss", "ignored_for_exact_identifier"} for item in semantic_context["term_misses"]))

    def test_search_page_size_does_not_hide_index_matches_or_expansion_evidence(self) -> None:
        rows = [
            self._pgs_metadata_row(
                pgs_id=f"PGS{900000 + index}",
                reported_trait=label, mapped_trait_labels=label, mapped_trait_ids="EFO_0004611",
            )
            for index, label in enumerate(["cholesterol"] * 51 + ["lipids"])
        ]
        with mock.patch.object(prs_pgs_catalog, "_fetch_score_metadata_rows", return_value=rows):
            result = call_operation("prs.search_scores", {
                "query": "cholesterol", "limit": 1,
                "semantic_context": {"raw_query": "cholesterol", "host_expansions": ["lipids"]},
            })
        with self.subTest("catalog"):
            self.assertEqual(result["summary"], {"matched_count": 52, "returned_count": 1})
        with self.subTest("evidence"):
            matches = result["semantic_context"]["term_matches"]
            self.assertEqual([(row["text"], row["matched_record_ids"]) for row in matches], [("lipids", ["PGS900051"])])
        with self.subTest("index"):
            listed = call_operation("genomi.search_indexes", {"source": "pgs_scores", "query": "cholesterol", "limit": 1})
            index = listed["search_results"][0]
            self.assertEqual((index["retrieval"]["matched_count"], len(index["hits"])), (51, 1))

    def test_score_and_index_search_match_the_original_trait_and_its_stem(self) -> None:
        rows = [
            self._pgs_metadata_row(
                pgs_id=f"PGS90000{index}", reported_trait=trait, mapped_trait_labels="", mapped_trait_ids="",
            )
            for index, trait in enumerate(["Allergies", "Allergy", "Allergic reactions"])
        ]
        with mock.patch.object(prs_pgs_catalog, "_fetch_score_metadata_rows", return_value=rows):
            scores = call_operation("prs.search_scores", {"query": "allergies"})
        listed = call_operation("genomi.search_indexes", {"source": "pgs_scores", "query": "allergies"})
        page, = listed["search_results"]
        expected = {"PGS900000", "PGS900001"}
        with self.subTest("catalog"):
            self.assertEqual(scores["summary"]["matched_count"], 2)
            self.assertEqual({row["pgs_id"] for row in scores["results"]}, expected)
        with self.subTest("index"):
            self.assertEqual(page["retrieval"]["matched_count"], 2)
            self.assertEqual({row["doc_id"] for row in page["hits"]}, expected)

    def test_search_scores_filters_by_efo_trait_id(self) -> None:
        rows = [
            self._pgs_metadata_row(
                pgs_id="PGS001987",
                reported_trait="Hair/balding pattern",
                mapped_trait_labels="balding measurement",
                mapped_trait_ids="EFO_0007825",
            ),
            self._pgs_metadata_row(
                pgs_id="PGS900010",
                reported_trait="LDL cholesterol",
                mapped_trait_labels="low density lipoprotein cholesterol measurement",
                mapped_trait_ids="EFO_0004611",
            ),
        ]

        with mock.patch.object(prs_pgs_catalog, "_fetch_score_metadata_rows", return_value=rows):
            result = call_operation("prs.search_scores", {"efo_id": "EFO:0007825", "limit": 5})

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["summary"]["matched_count"], 1)
        self.assertEqual([item["pgs_id"] for item in result["results"]], ["PGS001987"])

    def test_search_scores_refreshes_public_retrieval_index(self) -> None:
        library = library_manager.get("pgs-catalog-score-metadata")
        path = self.genomi_home / library.required_paths[0]
        path.parent.mkdir(parents=True)
        for score in ("PGS001987", "PGS001988"):
            row = self._pgs_metadata_row(
                pgs_id=score,
                name="Étude, phase 1\r\nsecond cohort",
                reported_trait="Hair/balding pattern",
                mapped_trait_labels="balding measurement",
                mapped_trait_ids="EFO_0007824; efo:0007825",
            )
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=row)
                writer.writeheader()
                writer.writerow(row)

            results = call_operation("prs.search_scores", {"query": "balding", "efo_id": "EFO_0007825"})
            hit, = results["results"]
            self.assertEqual((hit["pgs_id"], hit["name"]), (score, "Étude, phase 1\nsecond cohort"))
            listed = call_operation("genomi.search_indexes", {"source": "pgs_scores", "query": "balding"})
            page, = listed["search_results"]
            self.assertEqual(page["source"], "pgs_scores")
            self.assertEqual([item["doc_id"] for item in page["hits"]], [score])

    def test_search_scores_requires_installed_metadata_library(self) -> None:
        result = call_operation("prs.search_scores", {"query": "balding", "limit": 1})

        self.assertEqual(result["status"], "requires_library_install")
        self.assertFalse(result["tool_will_work"])
        self.assertEqual(result["missing_library"]["library"], "pgs-catalog-score-metadata")
        self.assertEqual(result["operation"], "prs.search_scores")
        self.assertIn("install_command", result["ask_user"])

    def test_private_tools_require_approval_for_existing_active_context(self) -> None:
        vcf = Path(self._home_tmp.name) / "sample.vcf"
        runtime_context.set_active_agi_from_source(
            vcf,
            status="parsed",
            agi_path=vcf.with_suffix(".sqlite"),
            genome_build="GRCh38",
        )

        with self.assertRaises(OperationError) as raised:
            call_operation("prs.calculate_score", {"pgs_id": "PGS900001"})
        self.assertEqual(raised.exception.code, "active_genome_index_approval_required")

    def test_active_agi_returns_requires_score_import_with_defaults(self) -> None:
        vcf = self._write_indexed_vcf("sample_requires_import.vcf")
        self._select_approved_agi(vcf)

        result = call_operation("prs.calculate_score", {"pgs_id": "PGS900001"})

        self.assertEqual(result["status"], "requires_score_import")
        self.assertTrue(result["personal_context"]["uses_personal_dna"])
        self.assertEqual(result["missing_library"]["library"], "PGS900001")
        self.assertEqual(result["missing_library"]["status"], "not_installed")
        self.assertIn("genomi call prs.import_scoring_file", result["ask_user"]["install_command"])
        self.assertIn("PGS900001", result["ask_user"]["question"])
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "blocked_missing_library")
        self.assertEqual(envelope["answer_readiness"], "needs_user_install")
        self.assertEqual(envelope["coverage"]["libraries"][0]["library"], "PGS900001")
        self.assertIn("genomi call prs.import_scoring_file", envelope["coverage"]["libraries"][0]["install_command"])
        defaults = {item["parameter"]: item for item in result["defaults_applied"]}
        self.assertEqual(defaults["genome_build"]["value"], "GRCh38")
        self.assertTrue(defaults["skip_ambiguous_palindromic"]["value"])

    def test_discovery_registers_all_prs_handlers(self) -> None:
        tools = {tool["name"]: tool for tool in list_operations(capability="polygenic-score")}

        self.assertEqual(
            set(tools),
            {
                "prs.search_scores",
                "prs.fetch_score_metadata",
                "prs.import_scoring_file",
                "prs.import_reference_genotypes",
                "prs.list_imported_scores",
                "prs.check_score_overlap",
                "prs.calculate_score",
                "prs.build_source_context",
            },
        )
        self.assertEqual(tools["prs.calculate_score"]["annotations"]["discoveryRole"], "entry_tool")
        self.assertEqual(tools["prs.calculate_score"]["annotations"]["privacyScope"], "local_private_prs_score")
        self.assertEqual(tools["prs.calculate_score"]["annotations"]["agiNeed"], "reference")
        self.assertIn("pgs_catalog_ftp", tools["prs.import_scoring_file"]["annotations"]["externalIO"])
