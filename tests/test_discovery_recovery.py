"""Exercise recovery through the public MCP boundary using an isolated runtime."""

from __future__ import annotations

import json
import os
import re
from unittest import mock

from genomi.interfaces import mcp
from genomi.operations import NAMESPACE_ORDER, OPERATIONS
from genomi.runtime import background_jobs, skill_assets
from tests.support.runtime.genomi import GenomiRuntimeTestCase


def _request(method: str, **params: object) -> dict:
    response = mcp.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    )
    assert response is not None
    return response


def _call(name: str, arguments: dict, *, failed: bool = True) -> dict:
    result = _request("tools/call", name=name, arguments=arguments)["result"]
    assert bool(result.get("isError")) == failed, result
    return json.loads(result["content"][0]["text"])


def search(text: str) -> dict:
    result = _call("genomi.list_resources", {"tools": {"match": text}}, failed=False)
    return result["toolset_disclosure"]["operation_matches"]


class DiscoveryRecoveryTests(GenomiRuntimeTestCase):
    def setUp(self) -> None:
        super().setUp()
        mcp._FAILED_CALL_COUNTS.clear()
        self.addCleanup(mcp._FAILED_CALL_COUNTS.clear)

    def test_discovery_index_round_trips_every_capability_and_namespace(self) -> None:
        result = _request("tools/list")["result"]
        index = result["capability_index"]
        self.assertEqual(next(iter(result)), "capability_index")
        self.assertLess(len(json.dumps(index).encode()), 4096)
        unknown = _request("tools/list", capability="unregistered")
        self.assertEqual(index, unknown["error"]["data"]["capability_index"])
        default_tools = {tool["name"] for tool in result["tools"]}
        namespaces = set()
        for capability, entry in index.items():
            with self.subTest(capability=capability):
                focused = _request("tools/list", capability=capability)["result"]
                context = focused["skill_context"]
                self.assertEqual(
                    entry["skill_documents"],
                    [doc["path"] for doc in context["documents"]],
                )
                self.assertEqual(
                    set(entry["namespaces"]),
                    {t["annotations"]["area"] for t in focused["tools"]},
                )
                self.assertEqual(
                    entry.get("default_complete", False),
                    all(t["name"] in default_tools for t in focused["tools"]),
                )
                if not context["default_complete"]:
                    names = {t["name"] for t in focused["tools"]}
                    self.assertTrue(entry["entry_operations"])
                    self.assertTrue(set(entry["entry_operations"]) <= names)
                    self.assertEqual(
                        set(entry["entry_operations"]),
                        {t["name"] for t in focused["tools"]
                         if t["annotations"]["discoveryRole"] == "entry_tool"},
                    )
                namespaces.update(entry["namespaces"])
        self.assertEqual(namespaces, set(NAMESPACE_ORDER))

    def test_named_inspection_returns_the_complete_contract_and_its_own_skill(self):
        def size(payload):
            return len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())

        categories = {}
        named_bytes = category_bytes = full_text_bytes = exact_text_bytes = 0
        for op in OPERATIONS:
            with self.subTest(operation=op.name):
                result = _request("tools/list", operation=op.name)["result"]
                self.assertEqual(result["tools"], [op.tool_definition()])
                capability = result["tools"][0]["annotations"]["toolCapability"]
                if capability not in categories:
                    categories[capability] = _request("tools/list", capability=capability)["result"]
                full = categories[capability]
                context = result["skill_context"]
                self.assertEqual(context["capabilities"], [capability])
                doc, = context["documents"]
                source = next(d["content"] for d in full["skill_context"]["documents"] if d["path"] == op.skill)
                heading = f"### {op.name}"
                if heading in source.splitlines():
                    lines = source.splitlines()
                    start = lines.index(heading)
                    end = next((i for i in range(start + 1, len(lines))
                                if lines[i].startswith(("## ", "### "))), len(lines))
                    self.assertIn("\n".join(lines[start:end]).strip(), doc["content"])
                    self.assertEqual(
                        [line for line in doc["content"].splitlines() if line.startswith("## ")],
                        [line for line in lines if line.startswith("## ")],
                    )
                else:
                    self.assertEqual(doc["content"], source)
                self.assertEqual(doc["path"], op.skill)
                self.assertEqual(doc["status"], "available")
                self.assertTrue(doc["content"])
                self.assertLessEqual(size(result), size(full))
                full_text_bytes += len(source.encode())
                exact_text_bytes += len(doc["content"].encode())
                named_bytes += size(result)
                category_bytes += size(full)
        print("Named inspection bytes", named_bytes, "category bytes", category_bytes)
        self.assertLess(named_bytes, category_bytes)
        self.assertLess(exact_text_bytes, 0.8 * full_text_bytes)

    def test_grouped_inspection_combines_only_requested_contracts_and_guidance(self):
        def sections(document):
            return re.split(r"(?=^#{2,3} )", document["content"], flags=re.MULTILINE)

        registry = {op.name: op for op in OPERATIONS}
        groups = [
            ["ancestry.project_pca", "ancestry.check_sample_overlap", "ancestry.list_reference_panels"],
            ["phenotype.normalize_terms", "phenotype.compare_drug_target_evidence"],
            ["genomi.parse_source", "active_genome_index.query_records"],
            ["research.list_sources", "gnomad.fetch_population_frequency", "journal.summarize"],
            [op.name for op in OPERATIONS[:8]],
        ]
        for names in groups:
            with self.subTest(names=names):
                expected = {}
                for name in names:
                    single = _request("tools/list", operation=name)["result"]
                    doc, = single["skill_context"]["documents"]
                    expected.setdefault(doc["path"], set()).update(sections(doc))
                with mock.patch.object(
                    skill_assets, "skill_document_path", wraps=skill_assets.skill_document_path
                ) as read:
                    result = _request("tools/list", operations=names)["result"]
                    self.assertCountEqual([call.args[0] for call in read.call_args_list], expected)
                self.assertEqual(result["tools"], [registry[name].tool_definition() for name in names])
                context = result["skill_context"]
                capabilities = {tool["annotations"]["toolCapability"] for tool in result["tools"]}
                self.assertEqual(context["capabilities"], sorted(capabilities))
                self.assertCountEqual([doc["path"] for doc in context["documents"]], expected)
                for doc in context["documents"]:
                    self.assertEqual(doc["status"], "available")
                    self.assertCountEqual(sections(doc), expected[doc["path"]])
                with (
                    mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1"),
                    mock.patch.object(background_jobs, "start_operation_job") as worker,
                    mock.patch("genomi.runtime.resources.list_resources") as inventory,
                ):
                    listed = _call("genomi.list_resources", {"tools": {"operations": names}}, failed=False)
                    self.assertEqual(listed, {"toolset_disclosure": result})
                    worker.assert_not_called()
                    inventory.assert_not_called()

    def test_grouped_inspection_rejects_the_entire_request_before_reading_skills(self):
        valid = ["variant.resolve", "variant.fetch_rsid_coordinates"]
        invalid = [
            {"operations": names} for names in (
                None, False, "variant.resolve", {}, [], valid[:1], valid * 2,
                [op.name for op in OPERATIONS[:9]],
                [valid[0], ""], [valid[0], " "], [valid[0], None], [valid[0], {}],
                [valid[0], "variant"], [valid[0], "variant.*"], [valid[0], " " + valid[1]],
            )
        ]
        for key, value in (
            ("operation", valid[0]), ("capability", "variant-evidence"),
            ("namespace", "variant"), ("match", "variant"), ("skill", "variant"),
        ):
            invalid.append({"operations": valid, key: value})
        with mock.patch.object(skill_assets, "skill_document_path") as read:
            for selectors in invalid:
                with self.subTest(selectors=selectors):
                    self.assertEqual(_request("tools/list", **selectors)["error"]["code"], -32602)
                    error = _call("genomi.list_resources", {"tools": selectors})
                    self.assertEqual(error["error"], "invalid_params")
            unknown = {"operations": [*valid, "variant.unknown"]}
            error = _request("tools/list", **unknown)["error"]
            self.assertEqual(error["code"], -32602)
            self.assertEqual(error["data"]["requested_operation"], "variant.unknown")
            result = _call("genomi.list_resources", {"tools": unknown})
            self.assertEqual(result["error"], "unknown_operation")
            self.assertEqual(result["requested_operation"], "variant.unknown")
            read.assert_not_called()

    def test_focused_help_keeps_authored_guidance_and_one_parameter_contract(self):
        from genomi.operations.registry.discovery import _operation_guidance

        content = (
            "## Shared guidance\n\n### clinvar.query_matches\n\nChoose source records.\n\n"
            "**Params**: `genes` (array of string).\n\nCheck review status.\n\n"
            "### clinvar.match_variants\n\nWrite the matches.\n\n**Params**: `force` (boolean).\n\n"
            "## Limitations\n\nOnly available evidence.\n"
        )
        rendered = _operation_guidance(content, {"clinvar.query_matches"}, exact=False)
        self.assertEqual(rendered, content.replace("**Params**: `genes` (array of string).\n\n", ""))
        expanded = _request("tools/list", operation="clinvar.query_matches")["result"]
        definition, = expanded["tools"]
        self.assertEqual(definition["inputSchema"]["properties"]["genes"]["items"]["type"], "string")
        self.assertIn("agi_id", definition["annotations"]["contextOptional"])
        self.assertIn("continue_match_query", expanded["skill_context"]["documents"][0]["content"])

    def test_invalid_named_inspection_rejects_ambiguous_requests_before_loading_skills(self):
        with mock.patch("genomi.runtime.skill_assets.skill_document_path") as read:
            for params in (
                {"operation": "variant.resolve", "capability": "clinvar"},
                {"operation": "variant.resolve", "namespace": "variant"},
                {"operation": "variant.resolve", "namespace": []},
                {"operation": "variant.resolve", "capability": False},
                {"operation": None},
                {"operation": []},
                {"operation": " "},
                {"operation": "prs.unknown"},
            ):
                with self.subTest(params=params):
                    self.assertEqual(_request("tools/list", **params)["error"]["code"], -32602)
            read.assert_not_called()

    def test_tool_only_host_can_inspect_contracts_without_inventory_or_workers(self):
        with (
            mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1"),
            mock.patch.object(background_jobs, "start_operation_job") as worker,
            mock.patch("genomi.runtime.resources.list_resources") as inventory,
        ):
            index = _request("tools/list")["result"]["capability_index"]
            result = _request("tools/call", name="genomi.list_resources", arguments={"tools": {}})["result"]
            self.assertFalse(result.get("isError"))
            (message,) = result["content"]
            # Measure what the agent actually receives, including any whitespace on the wire.
            self.assertLess(len(message["text"].encode()), 4096)
            self.assertEqual(json.loads(message["text"]), {"toolset_disclosure": {"capability_index": index}})
            for capability in index:
                with self.subTest(capability=capability):
                    params = {"capability": capability}
                    response = _call("genomi.list_resources", {"tools": params}, failed=False)
                    self.assertEqual(response["toolset_disclosure"], _request("tools/list", **params)["result"])
            for op in OPERATIONS:
                with self.subTest(operation=op.name):
                    params = {"operation": op.name}
                    response = _call("genomi.list_resources", {"tools": params}, failed=False)
                    self.assertEqual(response["toolset_disclosure"], _request("tools/list", **params)["result"])
            worker.assert_not_called()
            inventory.assert_not_called()

    def test_python_discovery_yields_local_callables_separately_from_operations(self):
        import genomi

        def find(text):
            result = _call("genomi.list_resources", {"tools": {"match": text}}, failed=False)
            return result["toolset_disclosure"]

        names = {f"genomi.{name}" for name in genomi.__all__ if callable(getattr(genomi, name))}
        result = find("python")
        self.assertEqual(set(result["python_matches"]), names)
        for query, name in (
            ("NumPy", "GenotypePanel"), ("phase blocks", "GenotypePanel"), ("allele_field", "GenotypePanel"),
            ("base_calls", "Callsets"), ("VCF BED", "Callsets"),
            ("project_haplotypes", "project_haplotypes"), ("GenomeTables", "GenomeTables"),
            ("ClinVar INFO", "GenomeTables"), ("info_fields", "GenomeTables"),
            ("match_calls", "GenomeTables"), ("pandas query_matches", "GenomeTables"),
        ):
            with self.subTest(query=query):
                matches = find(query)
                self.assertEqual(list(matches["python_matches"]), [f"genomi.{name}"])
                self.assertTrue(set(matches["operation_matches"]).issubset({op.name for op in OPERATIONS}))
        self.assertEqual(find("numpy unexpected_term").get("python_matches", {}), {})

    def test_python_discovery_resolves_public_method_names(self):
        import genomi

        for name in genomi.__all__:
            cls = getattr(genomi, name)
            if not isinstance(cls, type):
                continue
            for method in dir(cls):
                if method.startswith("_") or not callable(getattr(cls, method)):
                    continue
                query = f"genomi.{name}.{method}"
                with self.subTest(query=query):
                    result = _call("genomi.list_resources", {"tools": {"match": query}}, failed=False)
                    matches = result["toolset_disclosure"].get("python_matches", {})
                    self.assertEqual(list(matches), [f"genomi.{name}"])
                    self.assertIn(f"{name}.{method}", matches[f"genomi.{name}"])

    def test_python_method_search_shows_the_matching_evidence_without_scientific_imports(self):
        import subprocess
        import sys
        from pathlib import Path

        import genomi

        for query, target, detail in (
            ("VariantWindows.fetch", "VariantWindows", "VariantWindows.fetch"),
            ("VCF matrix", "GenotypePanel", "batch.gt"),
            ("VCF GT", "GenotypePanel", "p.batches"),
            ("VCF region", "Callsets", "Callsets.query"),
            ("VCF region", "GenotypePanel", "GenotypePanel.batches"),
            ("numeric_fields depth", "GenotypePanel", "numeric_fields"),
            ("mapped npy", "GenotypePanel", "GenotypePanel.arrays"),
            ("reciprocal liftover", "LocalChainPair", "LocalChainPair.map_position"),
            ("raw mask_overlap", "Callsets", "mask_covered_bases"),
            ("ClinVar single-sample", "GenomeTables", "GenomeTables.match_calls"),
            ("phase pairs", "project_haplotypes", "project_haplotypes(group, reference)"),
        ):
            with self.subTest(query=query):
                result = _call("genomi.list_resources", {"tools": {"match": query}}, failed=False)
                local = result["toolset_disclosure"]["python_matches"]
                self.assertIn(detail, local["genomi." + target])
        probe = subprocess.run(
            [
                sys.executable, "-I", "-S", "-B", "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "from genomi._python_api import python_matches; "
                "print(*python_matches('matrix region'))",
                str(Path(genomi.__file__).resolve().parents[1]),
            ],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(probe.stdout.strip(), "genomi.GenotypePanel")

    def test_python_method_search_requires_corresponding_details(self):
        from genomi._python_api import python_matches

        self.assertEqual(list(python_matches("VCF matrix")), ["genomi.GenotypePanel"])
        self.assertEqual(python_matches("mask_covered_bases allele_field"), {})
        self.assertEqual(python_matches("numeric_fields position_count"), {})
        self.assertEqual(python_matches("GT unexpected_term"), {})

    def test_literal_catalog_search_preserves_every_match_and_dispatch_scope(self):
        with (
            mock.patch("genomi.runtime.resources.list_resources") as inventory,
            mock.patch.object(background_jobs, "start_operation_job") as worker,
        ):
            hit = search(" REGion min_DEPTH region ")
            record = hit["active_genome_index.classify_region_callability"]
            self.assertIn("min_depth", record["matching_parameters"])
            self.assertTrue(record["description"])
            for query in ("sample records", "genomic intervals", "unfiltered gVCF observations", "phase sets"):
                self.assertIn("active_genome_index.query_records", search(query))
            self.assertIn("genomi.list_resources", search("focused skills"))
            region = search("regions")["active_genome_index.query_records"]
            self.assertIn("regions", region["matching_parameters"])
            record = search("sample records")["active_genome_index.query_records"]
            self.assertIn("sample", record["title"])
            self.assertIn("active_genome_index.inspect_reads", search("BAM reads"))
            self.assertTrue(search("append_entry")["journal.append_entry"]["direct_only"])
            self.assertEqual(search("overlap no_such_parameter_42"), {})
            self.assertEqual(search("clinvar gwas"), {})
            self.assertLess(len(search("using")), len(OPERATIONS) // 2)
            broad = search(".")
            self.assertEqual(list(broad), sorted(op.name for op in OPERATIONS))
            self.assertLess(len(json.dumps(broad).encode()), 12_000)
            worker.assert_not_called()
            inventory.assert_not_called()

    def test_empty_search_recovers_regular_forms_only_from_public_words(self):
        with (
            mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1"),
            mock.patch("genomi.runtime.resources.list_resources") as inventory,
            mock.patch("genomi.runtime.skill_assets.skill_document_path") as assets,
            mock.patch.object(background_jobs, "start_operation_job") as worker,
        ):
            for query, name, forms in (
                ("allele frequencies", "gnomad.fetch_population_frequency", {"frequencies": "frequency"}),
                ("Pathways", "pathway.retrieve_members", {"pathways": "pathway"}),
                ("publication study", "research.fetch_source_records", {"study": "studies"}),
                ("alleles frequencies", "gnomad.fetch_population_frequency",
                 {"alleles": "allele", "frequencies": "frequency"}),
            ):
                with self.subTest(query=query):
                    record = search(query)[name]
                    self.assertEqual(record["matching_word_forms"], forms)
                    for word in forms.values():
                        self.assertIn(word, record["description"] + record.get("title", ""))
            self.assertTrue(search("publication study")["research.fetch_source_records"]["direct_only"])
            inventory.assert_not_called()
            assets.assert_not_called()
            worker.assert_not_called()

    def test_word_forms_respect_literal_priority_and_identifier_boundaries(self):
        subset = [
            op for op in OPERATIONS if op.name in ("ancestry.project_pca", "prs.calculate_score")
        ]
        with mock.patch("genomi.operations.registry.table.OPERATIONS", subset):
            self.assertEqual(set(search("sample")), {op.name for op in subset})
            self.assertEqual(list(search("samples")), ["prs.calculate_score"])

        # The parameter max_population_frequency is a literal match only.
        parameters = search("allele frequency")["rare_variants.triage_candidates"]["matching_parameters"]
        self.assertIn("max_population_frequency", parameters)
        self.assertEqual(list(search("allele frequencies")), ["gnomad.fetch_population_frequency"])
        for query in (
            "allele frequencies no_such_field", "pathways mismatch", "frequencys",
            "max_population_frequencies", "nearest_reference_group", "gnomad.fetch_population_frequencies",
            "gnomads", "gnomADs", "genomis", "clinvars", "patients profiles", "CPICs", "rs429358s", "CYP2D6s", "PATHWAYS",
        ):
            with self.subTest(query=query):
                self.assertEqual(search(query), {})

    def test_schema_only_hosts_see_the_discovery_selectors_and_can_recover(self):
        result = _request("tools/list")["result"]
        listing = next(t for t in result["tools"] if t["name"] == "genomi.list_resources")
        selectors = listing["inputSchema"]["properties"]["tools"]["properties"]
        self.assertEqual(selectors["capability"]["enum"], list(result["capability_index"]))
        self.assertEqual(selectors["namespace"]["enum"], list(NAMESPACE_ORDER))
        for key, value, target in (
            ("capability", "prs", "polygenic-score"),
            ("namespace", "variant-evidence", "variant-evidence"),
            ("namespace", "ancestry.project_pca", "ancestry"),
        ):
            with self.subTest(key=key, value=value):
                error = _call("genomi.list_resources", {"tools": {key: value}})
                (fix,) = error["evidence_envelope"]["next_actions"]
                self.assertEqual(fix["params"], {"capability": target})
                recovered = _call("genomi.list_resources", {"tools": fix["params"]}, failed=False)
                self.assertTrue(recovered["toolset_disclosure"]["tools"])

    def test_starters_cover_distinct_evidence_types_before_expansion(self):
        index = _request("tools/list")["result"]["capability_index"]
        for job, capability in (
            ("active_genome_index.inspect_reads", "active-genome-index"),
            ("active_genome_index.query_records", "active-genome-index"),
            ("active_genome_index.join_sites", "active-genome-index"),
            ("clinvar.match_variants", "clinvar"),
            ("variant.find_gene_variants", "variant-evidence"),
            ("prs.check_score_overlap", "polygenic-score"),
            ("ancestry.project_pca", "ancestry"),
            ("functional_genomics.query_geo", "functional-genomics"),
        ):
            with self.subTest(job=job):
                self.assertIn(job, index[capability]["entry_operations"])

    def test_search_traces_each_match_to_its_declared_contract(self):
        with (
            mock.patch("genomi.runtime.resources.list_resources") as inventory,
            mock.patch("genomi.runtime.skill_assets.skill_document_path") as assets,
            mock.patch.object(background_jobs, "start_operation_job") as worker,
        ):
            for query, name, reason, field in (
                ("CPIC", "pharmacogenomics.fetch_clinpgx",
                 "matching_parameters", "guideline_source"),
                ("carrier", "phenotype.plan_risk_investigation",
                 "matching_parameters", "investigation_type"),
                ("CellMarker", "cell_type.retrieve_markers",
                 "matching_parameters", "source"),
                ("MSigDB Hallmark", "pathway.retrieve_members",
                 "matching_parameters", "source"),
                ("support_spans", "phenotype.compare_disease_evidence",
                 "matching_parameters", "source_records"),
                ("openFDA", "research.fetch_source_records",
                 "matching_parameters", "source"),
                ("VCF confidence", "active_genome_index.query_records",
                 "matching_parameters", "mask"),
                ("alleles alt min_depth", "active_genome_index.classify_genotype_support",
                 "matching_parameters", "min_depth"),
                ("PRS score_terms_export", "prs.check_score_overlap",
                 "matching_outputs", "score_terms_export"),
                ("nearest_reference_groups 1000g", "ancestry.project_pca",
                 "matching_outputs", "nearest_reference_groups"),
                ("nearest_reference_groups 1000g", "ancestry.project_pca",
                 "matching_sources", "ancestry-1000g-30x-grch38"),
                ("ncbi_geo_ftp", "functional_genomics.query_geo",
                 "matching_sources", "ncbi_geo_ftp"),
            ):
                with self.subTest(query=query):
                    result = _call("genomi.list_resources", {"tools": {"match": query}}, failed=False)
                    matches = result["toolset_disclosure"]["operation_matches"]
                    self.assertIn(field, matches[name][reason])
            inventory.assert_not_called()
            assets.assert_not_called()
            worker.assert_not_called()

    def test_invalid_tool_selectors_return_structured_failures(self):
        for options in (
            {"capability": " ", "namespace": False},
            {"operation": "prs.calculate_score", "namespace": "prs"},
            {"namespace": []}, {"skill": "unknown"}, {"operation": None},
            {"match": " "}, {"match": "a" * 161}, {"match": "region", "namespace": "prs"},
        ):
            with self.subTest(options=options):
                payload = _call("genomi.list_resources", {"tools": options})
                self.assertEqual(payload["error"], "invalid_params")
                self.assertEqual(payload["validation_errors"][0]["path"][0], "tools")

    def test_invalid_selectors_expose_an_executable_focused_request(self) -> None:
        for params, capability, tool in (
            ({"capability": "prs"}, "polygenic-score", "prs.search_scores"),
            (
                {"namespace": "analytical-grounding"},
                "analytical-grounding",
                "region.retrieve_features",
            ),
            (
                {"capability": "drug-targets"},
                "phenotype-gene",
                "phenotype.compare_drug_target_evidence",
            ),
            (
                {"namespace": "skills/gwas-catalog/SKILL.md"},
                "gwas-catalog",
                "gwas.compare_gene_associations",
            ),
        ):
            with self.subTest(params=params):
                error = _request("tools/list", **params)["error"]
                self.assertEqual(error["code"], -32602)
                self.assertLess(len(json.dumps(error).encode()), 1024)
                (action,) = error["data"]["next_actions"]
                self.assertEqual(action["params"], {"capability": capability})
                result = _request(action["method"], **action["params"])["result"]
                self.assertIn(
                    tool, {definition["name"] for definition in result["tools"]}
                )
                self.assertTrue(result["skill_context"]["documents"][0]["content"])

    def test_incompatible_filters_keep_the_two_valid_scopes_separate(self) -> None:
        error = _request("tools/list", namespace="gwas", capability="polygenic-score")[
            "error"
        ]
        self.assertEqual(
            [a["params"] for a in error["data"]["next_actions"]],
            [{"capability": "gwas-catalog"}, {"capability": "polygenic-score"}],
        )

    def test_wrong_prefix_only_suggests_registered_operations_in_that_scope(
        self,
    ) -> None:
        for name, matches in (
            ("polygenic-score.fetch_score_metadata", ["prs.fetch_score_metadata"]),
            (
                "drug-targets",
                [
                    "phenotype.compare_drug_target_evidence",
                    "phenotype.retrieve_disease_drug_targets",
                ],
            ),
            ("analytical-grounding.retrieve_features", ["region.retrieve_features"]),
        ):
            with (
                self.subTest(tool=name),
                mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1"),
                mock.patch.object(background_jobs, "start_operation_job") as queue,
            ):
                result = _call("genomi.invoke", {"tool": name, "params": {}})
                self.assertEqual(result["status"], "unknown_operation")
                self.assertEqual(result["available_operations"], matches)
                envelope = result["evidence_envelope"]
                self.assertEqual(envelope["answer_readiness"], "cannot_answer_yet")
                (action,) = envelope["next_actions"]
                tools = _request(action["method"], **action["params"])["result"][
                    "tools"
                ]
                skills = {tool["name"]: tool["annotations"]["skill"] for tool in tools}
                self.assertEqual(
                    set(result["skill_documents"]), {skills[match] for match in matches}
                )
                queue.assert_not_called()

    def test_declared_dependencies_form_a_runnable_read_only_check(self) -> None:
        result = _call(
            "genomi.check_libraries",
            {
                "libraries": [
                    "pharmacogenomics",
                    "prs.search_scores",
                    "gwas-catalog",
                    "polygenic-score",
                ]
            },
        )
        self.assertEqual(
            result["closest_libraries"], ["pgs-catalog-score-metadata", "pharmcat"]
        )
        (action,) = result["evidence_envelope"]["next_actions"]
        self.assertEqual(action["operation"], "genomi.check_libraries")
        checked = _call(action["operation"], action["params"], failed=False)
        self.assertEqual(
            {item["library"] for item in checked["libraries"]},
            {"pharmcat", "pgs-catalog-score-metadata", "gwas-catalog"},
        )

    def test_typo_candidates_need_a_choice_even_with_other_exact_matches(self) -> None:
        result = _call(
            "genomi.check_libraries", {"libraries": ["pharmacogenomics", "hpoo"]}
        )
        self.assertIn("hpo", result["closest_libraries"])
        self.assertEqual(
            result["evidence_envelope"]["next_actions"],
            [{"action": "choose_from_known_libraries"}],
        )

    def test_missing_genome_source_requests_the_input_before_starting_work(
        self,
    ) -> None:
        with (
            mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1"),
            mock.patch.object(background_jobs, "start_operation_job") as queue,
        ):
            result = _call("genomi.parse_source", {})
            self.assertEqual(
                result["evidence_envelope"]["next_actions"],
                [{"action": "ask_user_for_genome_source_path"}],
            )
            queue.assert_not_called()

    def test_intervals_require_assembly_and_one_coordinate_representation(self) -> None:
        def invoke(params):
            return _call("genomi.invoke", {"tool": "region.retrieve_features", "params": params})

        with mock.patch.object(background_jobs, "start_operation_job") as worker:
            empty = invoke({})
            self.assertEqual(empty["missing_required_params"], ["assembly"])
            actions = empty["evidence_envelope"]["next_actions"]
            self.assertEqual(actions[-1]["alternatives"], [["region"], ["chrom", "start", "end"]])
            for params in (
                {"start": 20, "chrom": "1"},
                {"region": "1:20", "end": 22},
                {"region": "1:20", "chrom": "2", "start": 10, "end": 20},
                {"chrom": "1", "start": 0, "end": 10},
            ):
                with self.subTest(params=params):
                    result = invoke({"assembly": "GRCh38", **params})
                    self.assertEqual(result["error"], "invalid_params")
                    self.assertFalse(result["evidence_envelope"]["negative_inference"]["allowed"])
            worker.assert_not_called()

    def test_missing_alternative_groups_only_request_outstanding_fields(self) -> None:
        for name, params, key, shape in (
            ("variant.resolve", {"chrom": "1"}, "pos", {"type": "integer"}),
            (
                "phenotype.compare_gene_hpo_evidence",
                {"genes": ["GENE"]},
                "hpo_ids",
                {"type": "array", "items": {"type": "string"}},
            ),
        ):
            with self.subTest(tool=name):
                result = _call("genomi.invoke", {"tool": name, "params": params})
                (action,) = result["evidence_envelope"]["next_actions"]
                self.assertEqual(action["action"], "complete_one_input_group")
                self.assertIn([key], action["alternatives"])
                self.assertEqual(result["accepted_params"][key], shape)
                self.assertEqual(
                    set(result["accepted_params"]),
                    {field for group in action["alternatives"] for field in group},
                )

    def test_empty_alternatives_are_missing_before_a_worker_can_run(self) -> None:
        for name, params, field in (
            ("variant.resolve", {"rsid": "  "}, "rsid"),
            (
                "phenotype.compare_gene_hpo_evidence",
                {"genes": ["GENE"], "hpo_ids": []},
                "hpo_ids",
            ),
            ("pathway.retrieve_members", {"pathway_name": ""}, "pathway_name"),
        ):
            with (
                self.subTest(tool=name),
                mock.patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1"),
                mock.patch.object(background_jobs, "start_operation_job") as queue,
            ):
                result = _call("genomi.invoke", {"tool": name, "params": params})
                self.assertEqual(result["status"], "invalid_params")
                (action,) = result["evidence_envelope"]["next_actions"]
                self.assertIn([field], action["alternatives"])
                queue.assert_not_called()

    def test_identifier_error_returns_the_declared_pattern(self) -> None:
        result = _call(
            "genomi.invoke",
            {"tool": "prs.fetch_score_metadata", "params": {"pgs_id": "invalid"}},
        )
        self.assertEqual(
            result["validation_errors"],
            [
                {
                    "constraint": "pattern",
                    "path": ["pgs_id"],
                    "expected": "^PGS[0-9]{6}$",
                }
            ],
        )
