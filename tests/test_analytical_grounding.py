from __future__ import annotations

import gzip
import io
import os
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

from genomi.capabilities.analytical_grounding import analytical_grounding, kegg
from genomi.evidence.envelope import derive_default_envelope
from genomi.interfaces.presentation import present_result
from genomi.operations import list_operations


class AnalyticalGroundingTests(unittest.TestCase):
    def test_reactome_pathway_members_project_relationship_records(self) -> None:
        result = analytical_grounding.retrieve_pathway_member_genes(
            pathway_id_or_name="R-HSA-70635",
            source="reactome",
            fetch_json=_fake_fetch_json,
        )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["source_coverage"]["coverage_state"], "data_returned")
        self.assertEqual(result["pathway"]["id"], "R-HSA-70635")
        self.assertEqual({member["gene_symbol"] for member in result["members"]}, {"OTC", "CPS1"})
        self.assertNotIn("answer", result)
        self.assertTrue(result["agent_decision_required"])

    def test_kegg_pathway_members_return_human_gene_symbols(self) -> None:
        result = analytical_grounding.retrieve_pathway_member_genes(
            pathway_id_or_name="hsa00010",
            source="kegg",
            fetch_text=_fake_fetch_text,
        )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["pathway"]["source"], "kegg")
        self.assertEqual([member["gene_symbol"] for member in result["members"]], ["HK1", "GPI"])
        self.assertEqual(
            result["source_evidence"],
            {"source": "KEGG REST", "relationship_type": "pathway_member", "evidence_class": "kegg_pathway_membership"},
        )
        self.assertEqual(
            result["members"][0],
            {
                "gene_symbol": "HK1",
                "source_evidence": {
                    "source_record_id": "hsa00010|hsa:3098",
                    "reference": "https://www.kegg.jp/entry/hsa00010+hsa:3098",
                },
            },
        )

    def test_pathway_members_cut_at_the_limit_state_how_many_matched(self) -> None:
        result = analytical_grounding.retrieve_pathway_member_genes(
            pathway_id_or_name="hsa00010",
            source="kegg",
            limit=1,
            fetch_text=_fake_fetch_text,
        )

        self.assertEqual([member["gene_symbol"] for member in result["members"]], ["HK1"])
        self.assertEqual(
            result["coverage"],
            {"returned_member_count": 1, "source": "kegg", "matched_member_count": 2, "truncated": True},
        )

        whole = analytical_grounding.retrieve_pathway_member_genes(
            pathway_id_or_name="hsa00010",
            source="kegg",
            fetch_text=_fake_fetch_text,
        )
        self.assertEqual(whole["coverage"], {"returned_member_count": 2, "source": "kegg"})

    def test_kegg_pathway_name_resolves_to_the_human_pathway(self) -> None:
        result = analytical_grounding.retrieve_pathway_member_genes(
            pathway_id_or_name="Glycolysis / Gluconeogenesis",
            source="kegg",
            fetch_text=_fake_fetch_text,
        )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["pathway"]["id"], "hsa00010")
        self.assertEqual([member["gene_symbol"] for member in result["members"]], ["HK1", "GPI"])

    def test_kegg_overview_map_members_come_from_its_gene_links(self) -> None:
        result = analytical_grounding.retrieve_pathway_member_genes(
            pathway_id_or_name="hsa01200",
            source="kegg",
            limit=2,
            fetch_text=_fake_fetch_text,
        )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual([member["gene_symbol"] for member in result["members"]], ["HK1", "GPI"])
        self.assertEqual(
            result["coverage"],
            {"returned_member_count": 2, "source": "kegg", "matched_member_count": 3, "truncated": True},
        )

    def test_many_kegg_genes_are_named_from_one_listing(self) -> None:
        requested: list[str] = []

        def fetch_text(url: str) -> str:
            requested.append(url)
            return "".join(
                f"hsa:{number}\tCDS\t8:100..200\tGENE{number}, ALIAS{number}; description\n" for number in range(1, 200)
            )

        symbols = kegg.gene_symbols(
            [f"hsa:{number}" for number in range(1, 61)], api_base="https://rest.kegg.jp", fetch_text=fetch_text
        )

        self.assertEqual(requested, ["https://rest.kegg.jp/list/hsa"])
        self.assertEqual(len(symbols), 60)
        self.assertEqual(symbols["hsa:60"], "GENE60")

    def test_unknown_kegg_pathway_is_reported_as_not_found(self) -> None:
        result = analytical_grounding.retrieve_pathway_member_genes(
            pathway_id_or_name="hsa99999",
            source="kegg",
            fetch_text=_fake_fetch_text,
        )

        self.assertEqual(result["status"], "pathway_not_found")
        self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
        envelope = derive_default_envelope("pathway.retrieve_members", result)
        self.assertEqual(envelope["finding_state"], "not_assessed")

    def test_pathway_members_use_host_semantic_pathway_hint(self) -> None:
        result = analytical_grounding.retrieve_pathway_member_genes(
            pathway_id_or_name="nitrogen waste pathway",
            source="reactome",
            fetch_json=_fake_fetch_json,
            semantic_context={
                "raw_query": "genes in the nitrogen waste pathway",
                "host_expansions": ["R-HSA-70635"],
                "host_entities": [{"text": "R-HSA-70635", "type": "pathway"}],
            },
        )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["pathway"]["id"], "R-HSA-70635")
        accepted = {item["text"] for item in result["semantic_context"]["term_matches"]}
        self.assertIn("R-HSA-70635", accepted)

    def test_msigdb_hallmark_members_use_supplied_gmt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gmt = Path(tmp) / "hallmark.gmt"
            gmt.write_text(
                "HALLMARK_G2M_CHECKPOINT\thttps://example.test/msigdb\tCDK1\tCCNB1\n",
                encoding="utf-8",
            )

            result = analytical_grounding.retrieve_pathway_member_genes(
                pathway_id_or_name="G2M checkpoint",
                source="msigdb_hallmark",
                msigdb_gmt=gmt,
                msigdb_version="test",
            )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["pathway"]["id"], "HALLMARK_G2M_CHECKPOINT")
        self.assertEqual({member["gene_symbol"] for member in result["members"]}, {"CDK1", "CCNB1"})

    def test_free_text_pathway_without_source_requires_declared_source(self) -> None:
        result = analytical_grounding.retrieve_pathway_member_genes(
            pathway_id_or_name="Urea cycle",
            fetch_json=_fake_fetch_json,
        )

        self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(result["status"], "source_required")
        self.assertNotIn("members", result)
        self.assertTrue(result["resolution_candidates"])

    def test_pathway_source_failure_reports_source_unavailable(self) -> None:
        result = analytical_grounding.retrieve_pathway_member_genes(
            pathway_id_or_name="R-HSA-70635",
            source="reactome",
            fetch_json=_raise_url_error,
        )

        self.assertEqual(result["status"], "source_unavailable")
        self.assertEqual(result["coverage_state"], "source_unavailable")
        self.assertEqual(result["source_coverage"]["coverage_state"], "source_unavailable")
        self.assertTrue(result["source_coverage"]["sources_consulted_but_unavailable"])

    def test_hpa_cell_type_markers_project_marker_records(self) -> None:
        result = analytical_grounding.retrieve_canonical_markers(
            cell_type_id_or_name="hepatocytes",
            source="hpa",
            fetch_json=_fake_fetch_json,
            fetch_bytes=_fake_fetch_bytes,
        )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["cell_type"]["source"], "hpa")
        self.assertEqual([marker["gene_symbol"] for marker in result["markers"]], ["ABCB4", "ABCC2"])
        self.assertEqual(result["markers"][0]["marker_strength"]["expression_unit"], "nCPM")
        self.assertEqual(result["source_evidence"]["source"], "Human Protein Atlas")
        self.assertEqual(sorted(result["markers"][0]["source_evidence"]), ["reference", "source_record_id"])
        self.assertNotIn("answer", result)

    def test_cell_type_markers_use_host_semantic_cell_hint(self) -> None:
        result = analytical_grounding.retrieve_canonical_markers(
            cell_type_id_or_name="liver cells",
            source="hpa",
            fetch_json=_fake_fetch_json,
            fetch_bytes=_fake_fetch_bytes,
            semantic_context={
                "raw_query": "markers for liver cells",
                "host_expansions": ["hepatocytes"],
                "host_entities": [{"text": "hepatocytes", "type": "cell_type"}],
            },
        )

        self.assertEqual(result["coverage_state"], "data_returned")
        accepted = {item["text"] for item in result["semantic_context"]["term_matches"]}
        self.assertIn("hepatocytes", accepted)

    def test_cell_marker_source_failure_reports_source_unavailable(self) -> None:
        result = analytical_grounding.retrieve_canonical_markers(
            cell_type_id_or_name="hepatocytes",
            source="hpa",
            fetch_json=_raise_url_error,
            fetch_bytes=_fake_fetch_bytes,
        )

        self.assertEqual(result["status"], "source_unavailable")
        self.assertEqual(result["coverage_state"], "source_unavailable")
        self.assertEqual(result["source_coverage"]["coverage_state"], "source_unavailable")
        self.assertTrue(result["source_coverage"]["sources_consulted_but_unavailable"])

    def test_table_cell_type_markers_return_clean_empty_for_in_scope_absence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            table = Path(tmp) / "markers.tsv"
            table.write_text(
                "cell_type\tgene_symbol\tmarker_strength\tlineage_context\n"
                "hepatocytes\tALB\tstrong\tepithelium\n",
                encoding="utf-8",
            )

            result = analytical_grounding.retrieve_canonical_markers(
                cell_type_id_or_name="podocytes",
                source="cellmarker",
                marker_table=table,
            )

        self.assertEqual(result["coverage_state"], "in_scope_empty")
        self.assertEqual(result["status"], "no_canonical_markers")
        self.assertNotIn("markers", result)

    def test_marker_table_delimiter_comes_from_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name, content in (
                ("markers.tsv", "cell_type\tgene_symbol\treference\nexample\tTAG1\ta,b,c,d,e,f,g\n"),
                ("markers.csv", '\ufeff"cell_type",gene_symbol,reference\nexample,TAG1,"a,b,c,d,e,f,g"\n'),
                ("tabs.csv", 'cell_type,gene_symbol,reference,"source\tnote"\nexample,TAG1,"a,b,c,d,e,f,g",foo\n'),
                ("lines.csv", 'cell_type,gene_symbol,reference,"source\nnote"\nexample,TAG1,"a,b,c,d,e,f,g",foo\n'),
            ):
                with self.subTest(name=name):
                    table = Path(tmp) / name
                    table.write_text(content, encoding="utf-8")
                    result = analytical_grounding.retrieve_canonical_markers(
                        cell_type_id_or_name="example", source="cellmarker", marker_table=table,
                    )
                    self.assertEqual(result["coverage_state"], "data_returned")
                    self.assertEqual(result["markers"][0]["gene_symbol"], "TAG1")
                    self.assertEqual(result["markers"][0]["source_evidence"]["reference"], "a,b,c,d,e,f,g")

    def test_invalid_marker_table_reports_unavailable_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            table = Path(tmp) / "markers.csv"
            for content in (
                "label,value\nexample,TAG1\n",
                'cell_type,gene_symbol\nexample,"TAG1\n',
                "cell_type,gene_symbol\nexample,TAG1,extra\n",
                "cell_type,gene_symbol\nexample\n",
                "cell_type,gene_symbol,gene_symbol\nexample,TAG1,TAG2\n",
                "cell_type,gene_symbol,GENE_SYMBOL\nexample,TAG1,TAG2\n",
            ):
                with self.subTest(content=content):
                    table.write_text(content, encoding="utf-8")
                    result = analytical_grounding.retrieve_canonical_markers(
                        cell_type_id_or_name="example", source="cellmarker", marker_table=table,
                    )
                    self.assertEqual(result["coverage_state"], "source_unavailable")
                    self.assertEqual(result["status"], "source_unavailable")

    def test_damaged_gzip_marker_table_reports_unavailable_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            table = Path(tmp) / "markers.csv.gz"
            data = gzip.compress(b"cell_type,gene_symbol\nexample,TAG1\n")
            table.write_bytes(data)
            result = analytical_grounding.retrieve_canonical_markers(
                cell_type_id_or_name="example", source="cellmarker", marker_table=table,
            )
            self.assertEqual(result["markers"][0]["gene_symbol"], "TAG1")

            for damage, content in (("truncated", data[:-1]), ("invalid deflate block", data[:10] + b"\xff" + data[11:])):
                with self.subTest(damage=damage):
                    table.write_bytes(content)
                    result = analytical_grounding.retrieve_canonical_markers(
                        cell_type_id_or_name="example", source="cellmarker", marker_table=table,
                    )
                    self.assertEqual(result["status"], "source_unavailable")
                    self.assertEqual(result["coverage_state"], "source_unavailable")
                    self.assertTrue(result["source_coverage"]["sources_consulted_but_unavailable"])

    def test_cellmarker_table_prefers_cell_name_and_gene_symbol_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            table = Path(tmp) / "cellmarker.tsv"
            table.write_text(
                "species\tcell_type\tcell_name\tmarker\tSymbol\ttissue_type\n"
                "Human\tNormal cell\tMacrophage\tCD16\tFCGR3A\tLung\n",
                encoding="utf-8",
            )

            result = analytical_grounding.retrieve_canonical_markers(
                cell_type_id_or_name="Macrophage",
                source="cellmarker",
                marker_table=table,
            )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["markers"][0]["gene_symbol"], "FCGR3A")

    def test_region_feature_annotation_overlaps_gencode_and_encode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gtf = Path(tmp) / "gencode.gtf"
            bed = Path(tmp) / "ccre.bed"
            gtf.write_text(
                'chr1\tGENCODE\tgene\t1000\t1500\t.\t+\t.\tgene_id "ENSG1"; gene_name "GENE1"; gene_type "protein_coding";\n'
                'chr1\tGENCODE\texon\t1100\t1200\t.\t+\t.\tgene_id "ENSG1"; gene_name "GENE1"; transcript_id "ENST1";\n',
                encoding="utf-8",
            )
            bed.write_text("chr1\t1149\t1300\tEH38E1\t0\t.\t1150\t1300\t255,0,0\tpromoter-like\n", encoding="utf-8")

            result = analytical_grounding.retrieve_region_feature_annotation(
                region="1:1150-1175",
                assembly="GRCh38",
                gencode_gtf=gtf,
                encode_ccre_bed=bed,
            )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["classification"]["distance_to_nearest_TSS"], 150)
        self.assertEqual({feature["source"] for feature in result["features"]}, {"GENCODE", "ENCODE cCRE"})
        self.assertIn("GENCODE GTF", result["source_coverage"]["sources_consulted"])
        self.assertIn("ENCODE cCRE BED", result["source_coverage"]["sources_consulted"])

    def test_region_points_and_invalid_coordinate_strings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bed = Path(tmp) / "track.bed"
            bed.write_text("chr3\t1249\t1250\tfeature\n")
            params = {"assembly": "GRCh38", "encode_ccre_bed": bed}
            lookup = analytical_grounding.retrieve_region_feature_annotation
            point = lookup(**params, region="chr3:1,250")
            explicit = lookup(**params, chrom="3", start=1250, end=1250)
            self.assertEqual(point["features"], explicit["features"])
            self.assertEqual(point["features"][0]["overlap_bp"], 1)
            for region in ("chr:1", "3:,", "3:1,,250", "3:1,25", "3:10-9"):
                with self.subTest(region=region):
                    result = lookup(**params, region=region)
                    self.assertEqual(result["status"], "invalid_interval")
                    self.assertEqual(result["coverage_state"], "out_of_scope_for_input")

    def test_region_feature_annotation_rejects_unsupported_assembly(self) -> None:
        result = analytical_grounding.retrieve_region_feature_annotation(
            region="1:100-200",
            assembly="mm10",
            gencode_gtf="unused.gtf",
        )

        self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(result["status"], "unsupported_assembly")
        self.assertEqual(result["features"], [])

    def test_region_feature_annotation_reports_source_unavailable_for_missing_files(self) -> None:
        result = analytical_grounding.retrieve_region_feature_annotation(
            region="1:100-200",
            assembly="GRCh38",
            gencode_gtf="/definitely/not/here.gtf",
        )

        self.assertEqual(result["coverage_state"], "source_unavailable")
        self.assertEqual(result["status"], "source_unavailable")
        self.assertEqual(result["features"], [])
        self.assertEqual(result["source_coverage"]["coverage_state"], "source_unavailable")
        self.assertTrue(result["source_coverage"]["sources_consulted_but_unavailable"])

    def test_region_feature_annotation_uses_installed_default_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GENOMI_HOME": tmp}):
            gtf = analytical_grounding.analytical_library_path("gencode-grch38")
            gtf.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(gtf, "wt", encoding="utf-8") as handle:
                handle.write('chr1\tGENCODE\tgene\t1000\t1500\t.\t+\t.\tgene_id "ENSG1"; gene_name "GENE1";\n')

            result = analytical_grounding.retrieve_region_feature_annotation(
                region="1:1100-1200",
                assembly="GRCh38",
            )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["query"]["gencode_gtf"], str(gtf))
        self.assertEqual(result["features"][0]["gene_symbol"], "GENE1")

    def test_region_feature_annotation_grch37_degrades_to_gencode_without_ccre(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GENOMI_HOME": tmp}):
            gtf = analytical_grounding.analytical_library_path("gencode-grch37")
            gtf.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(gtf, "wt", encoding="utf-8") as handle:
                handle.write('chr1\tGENCODE\tgene\t1000\t1500\t.\t+\t.\tgene_id "ENSG1"; gene_name "GENE1";\n')

            result = analytical_grounding.retrieve_region_feature_annotation(
                region="1:1100-1200",
                assembly="GRCh37",
            )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["query"]["gencode_gtf"], str(gtf))
        self.assertEqual(result["query"]["encode_ccre_bed"], "")
        self.assertEqual({feature["source"] for feature in result["features"]}, {"GENCODE"})

    def test_region_feature_annotation_reports_missing_default_library_install_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GENOMI_HOME": tmp}):
            result = analytical_grounding.retrieve_region_feature_annotation(
                region="1:1100-1200",
                assembly="GRCh38",
            )

        self.assertEqual(result["status"], "requires_library_install")
        self.assertFalse(result["tool_will_work"])
        self.assertEqual(result["missing_library"]["library"], "gencode-grch38")
        self.assertIn("--libraries gencode-grch38", result["ask_user"]["install_command"])

    def test_cellmarker_uses_installed_default_marker_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GENOMI_HOME": tmp}):
            table = analytical_grounding.analytical_library_path("cellmarker-human")
            table.parent.mkdir(parents=True, exist_ok=True)
            table.write_text(
                "cell_type\tgene_symbol\tlineage_context\n"
                "Hepatocyte\tALB\tLiver\n",
                encoding="utf-8",
            )

            result = analytical_grounding.retrieve_canonical_markers(
                cell_type_id_or_name="Hepatocyte",
                source="cellmarker",
            )

        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["markers"][0]["gene_symbol"], "ALB")

    def test_cellmarker_reports_missing_default_library_install_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GENOMI_HOME": tmp}):
            result = analytical_grounding.retrieve_canonical_markers(
                cell_type_id_or_name="Hepatocyte",
                source="cellmarker",
            )

        self.assertEqual(result["status"], "requires_library_install")
        self.assertEqual(result["missing_library"]["library"], "cellmarker-human")
        self.assertIn("CellMarker", result["how_it_helps"])

    def test_msigdb_reports_manual_library_install_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GENOMI_HOME": tmp}):
            result = analytical_grounding.retrieve_pathway_member_genes(
                pathway_id_or_name="HALLMARK_APOPTOSIS",
                source="msigdb_hallmark",
            )

        self.assertEqual(result["status"], "requires_library_install")
        self.assertEqual(result["coverage_state"], "source_unavailable")
        self.assertEqual(
            result["source_coverage"]["sources_consulted_but_unavailable"],
            [{"source": "MSigDB Hallmark GMT", "error": "msigdb-hallmark library is not installed"}],
        )
        self.assertTrue(result["missing_library"]["manual_source_required"])
        self.assertIn("--msigdb-gmt", result["ask_user"]["install_command"])
        presented = present_result("pathway.retrieve_members", result)
        self.assertEqual(
            presented["ask_user"]["install_command"],
            "genomi install --libraries msigdb-hallmark --msigdb-gmt <h.all.symbols.gmt>",
        )

    def test_operation_metadata_exposes_analytical_grounding_capability(self) -> None:
        capability_tools = {tool["name"]: tool for tool in list_operations(capability="analytical-grounding")}

        self.assertIn("pathway.retrieve_members", capability_tools)
        self.assertIn("cell_type.retrieve_markers", capability_tools)
        self.assertIn("region.retrieve_features", capability_tools)
        self.assertEqual(capability_tools["pathway.retrieve_members"]["annotations"]["toolCapability"], "analytical-grounding")
        self.assertEqual(capability_tools["pathway.retrieve_members"]["annotations"]["operationScope"], "read")
        self.assertEqual(capability_tools["pathway.retrieve_members"]["annotations"]["privacyScope"], "public_metadata")
        self.assertEqual(capability_tools["region.retrieve_features"]["annotations"]["discoveryRole"], "entry_tool")


def _fake_fetch_json(url: str):
    if "/data/query/R-HSA-70635" in url:
        return {
            "stId": "R-HSA-70635",
            "displayName": "Urea cycle",
            "schemaClass": "Pathway",
            "species": {"displayName": "Homo sapiens"},
            "summation": [{"text": "Urea cycle pathway."}],
        }
    if "/data/participants/R-HSA-70635" in url:
        return [
            {
                "peDbId": 1,
                "refEntities": [
                    {
                        "stId": "uniprot:P00480",
                        "identifier": "P00480",
                        "displayName": "UniProt:P00480 OTC",
                        "url": "http://purl.uniprot.org/uniprot/P00480",
                    }
                ],
            },
            {
                "peDbId": 2,
                "refEntities": [
                    {
                        "stId": "uniprot:P31327",
                        "identifier": "P31327",
                        "displayName": "UniProt:P31327 CPS1",
                        "url": "http://purl.uniprot.org/uniprot/P31327",
                    }
                ],
            },
        ]
    if "/search_download.php" in url and "cell_type_category_rna%3Ahepatocytes%3B" in url:
        return [
            {
                "Gene": "ABCB4",
                "Gene synonym": ["MDR3"],
                "Ensembl": "ENSG00000005471",
                "Gene description": "ATP binding cassette subfamily B member 4",
                "RNA single cell type specificity": "Cell type enriched",
                "RNA single cell type distribution": "Detected in many",
                "RNA single cell type specificity score": "5",
                "RNA single cell type specific nCPM": {"Hepatocytes": "614.1"},
            },
            {
                "Gene": "ABCC2",
                "Gene synonym": ["MRP2"],
                "Ensembl": "ENSG00000023839",
                "Gene description": "ATP binding cassette subfamily C member 2",
                "RNA single cell type specificity": "Cell type enriched",
                "RNA single cell type distribution": "Detected in many",
                "RNA single cell type specificity score": "4",
                "RNA single cell type specific nCPM": {"Hepatocytes": "583.5"},
            },
        ]
    raise AssertionError(f"Unexpected URL: {url}")


def _fake_fetch_text(url: str) -> str:
    if url.endswith("/get/hsa00010"):
        return """ENTRY       hsa00010                    Pathway
NAME        Glycolysis / Gluconeogenesis - Homo sapiens (human)
GENE        3098  HK1; hexokinase 1 [KO:K00844] [EC:2.7.1.1]
            2821  GPI; glucose-6-phosphate isomerase [KO:K01810] [EC:5.3.1.9]
COMPOUND    C00022  Pyruvate
"""
    if url.endswith("/find/pathway/Glycolysis%20Gluconeogenesis"):
        return "map00010\tGlycolysis / Gluconeogenesis\n"
    if url.endswith("/get/hsa01200"):
        return """ENTRY       hsa01200                    Pathway
NAME        Carbon metabolism - Homo sapiens (human)
CLASS       Metabolism; Global and overview maps
"""
    if url.endswith("/link/hsa/hsa01200"):
        return "path:hsa01200\thsa:3098\npath:hsa01200\thsa:2821\npath:hsa01200\thsa:5315\n"
    if url.endswith("/list/hsa:3098+hsa:2821"):
        return "hsa:3098\tHK1, HK, HXK1; hexokinase 1\nhsa:2821\tGPI, AMF, NLK; glucose-6-phosphate isomerase\n"
    if url.endswith("/get/hsa99999"):
        return ""
    raise AssertionError(f"Unexpected URL: {url}")


def _fake_fetch_bytes(url: str) -> bytes:
    if url.endswith("/rna_single_cell_type_cell_types.tsv.zip"):
        return _zip_bytes(
            "rna_single_cell_type_cell_types.tsv",
            "Cell type\tCell type group\tCell type class\nhepatocytes\thepatocytes\tspecialized epithelial cells\n",
        )
    raise AssertionError(f"Unexpected URL: {url}")


def _raise_url_error(_url: str):
    raise urllib.error.URLError("source down")


def _zip_bytes(name: str, text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, text)
    return buffer.getvalue()


if __name__ == "__main__":
    unittest.main()
