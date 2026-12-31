"""Public/synthetic probes of the shared, operation-scoped research contract."""

import math

import pytest

from genomi.capabilities.gwas.gwas.phenotype_match import _phenotype_match
from genomi.capabilities.gwas.gwas.ranking import _pvalue_support_level
from genomi.operations import OPERATIONS, OperationError, call_operation
from genomi.operations.registry.table import get_operation
from genomi.retrieval.hybrid import RetrievalDocument, RetrievalQuery, search
from genomi.runtime.research_parameters import declared_controls, parameter_groups, research_parameters


def scoped(operation, **params):
    return research_parameters(get_operation(operation).input_schema["properties"], params)


def test_every_control_is_discoverable_and_validated():
    declared = {}
    for operation in OPERATIONS:
        props = operation.input_schema.get("properties", {})
        controls = declared_controls(props)
        if not controls:
            continue
        tool = operation.tool_definition()
        defaults = {item["parameter"]: item.get("value") for item in tool["annotations"]["parameterDefaults"]}
        for name, control in controls.items():
            declared[name] = props[name]
            assert defaults[name] == control.value() == control.default
            if props[name]["type"] in {"boolean", "string"}:
                for choice in props[name].get("enum", (True, False)):
                    control.validate(choice)
                for invalid in (None, 0, "bogus"):
                    with pytest.raises(ValueError):
                        control.validate(invalid)
                continue
            control.validate(control.minimum)
            control.validate(control.default)
            control.validate(control.maximum)
            for value in (None, True, "1", math.inf, -math.inf, math.nan, control.maximum + 1, control.minimum - 1):
                with pytest.raises(ValueError):
                    control.validate(value)
    groups = [item for group in parameter_groups().values() for item in group["properties"].items()]
    assert len(dict(groups)) == len(groups)
    assert declared == dict(groups)


@pytest.mark.parametrize("operation,params", [
    ("gwas.compare_variant_associations", {"high_support_max_pvalue": 0.01}),
    ("clinvar.scan_candidates", {"rare_frequency_max": 0.01}),
    ("prs.calculate_score", {"high_score_overlap": 0.4}),
    ("ancestry.project_pca", {"high_ancestry_overlap": 0.3}),
    ("health_markers.scan_markers", {"min_depth": 1.2}),
    ("region.retrieve_features", {"min_depth": 8}),
    ("sequence.match_reference", {"min_record_coverage": math.nan}),
])
def test_invalid_research_parameters_fail_before_data_access(operation, params):
    with pytest.raises(OperationError) as caught:
        call_operation(operation, params)
    assert caught.value.code == "invalid_params"


def test_gwas_cutoffs_preserve_exact_match_and_extreme_values():
    assert _pvalue_support_level(1e-7) == "medium"
    with scoped("gwas.compare_variant_associations", high_support_max_pvalue=1e-7,
                medium_support_max_pvalue=1e-6, min_trait_overlap_tokens=2):
        assert _pvalue_support_level(1e-7) == "high"
        assert _pvalue_support_level(2e-6) == "low"
        assert _pvalue_support_level("2e-369") == "high"
        assert _pvalue_support_level(None) == "none"
        assert _phenotype_match("cholesterol", ["cholesterol"])["score"] > 0
        assert _phenotype_match("plasma cholesterol", ["serum cholesterol"])["score"] == 0
    assert _pvalue_support_level(1e-7) == "medium"


def test_reference_coverage_filters_before_the_display_limit(tmp_path):
    ref = tmp_path / "fixture.fa"
    ref.write_text(">a\nAACGTT\n>b\nAACG\n")
    params = {"sequence": "AACG", "reference_fasta": str(ref), "max_matches": 1}
    op = "sequence.match_reference"
    initial = call_operation(op, params)
    assert initial["reference_matches"][0]["record_id"] == "a"
    result = call_operation("genomi.invoke", {"tool": op, "params": dict(params, min_record_coverage=0.9)})
    assert result["reference_matches"][0]["record_id"] == "b"
    assert result["research_parameters"] == {"min_record_coverage": 0.9}
    defaults = {v["parameter"]: v["value"] for v in result["defaults_applied"]}
    assert defaults["min_query_coverage"] == 0
    assert "min_record_coverage" not in defaults


def test_feature_overlap_is_inclusive_for_bed_and_gtf(tmp_path):
    bed, gtf = tmp_path / "test.bed", tmp_path / "test.gtf"
    bed.write_text("chr1\t99\t104\tfeature\n")
    gtf.write_text('chr1\ttest\tgene\t100\t104\t.\t+\t.\tgene_id "feature"; gene_name "example";\n')
    params = {"assembly": "GRCh38", "region": "1:102-106", "gencode_gtf": str(gtf), "encode_ccre_bed": str(bed)}
    matches = call_operation("region.retrieve_features", dict(params, min_overlap_bp=3))
    assert [f["overlap_bp"] for f in matches["features"]] == [3, 3]
    assert matches["classification"]["dominant_feature_class"] == "gene"
    filtered = call_operation("region.retrieve_features", dict(params, min_overlap_bp=4))
    assert filtered["features"] == []
    assert filtered["coverage"]["below_threshold_feature_count"] == 2
    assert filtered["classification"]["dominant_feature_class"] == "unclassified"
    assert filtered["classification"]["nearest_tss_position"] == matches["classification"]["nearest_tss_position"] == 100


def test_search_fusion_records_effect_of_rank_constant():
    def second_hit():
        return search(
            documents=[RetrievalDocument(name, {"title": "example"}, {}) for name in ("one", "two")],
            queries=[RetrievalQuery("example", "query")],
            field_weights={"title": 1.0},
        )["hits"][1]

    for op in ("journal.search_entries", "research.search"):
        with scoped(op, rank_fusion_constant=8):
            hit = second_hit()
            assert hit.score == hit.streams[0]["rrf_contribution"] == 0.1
    assert second_hit().score == 1 / 62


@pytest.mark.parametrize("operation", ["gwas.compare_gene_associations", "gwas.compare_variant_associations"])
def test_gwas_query_breadth_and_overlap_are_independent(operation):
    from genomi.capabilities.gwas.gwas.phenotype_match import _semantic_trait_queries
    from genomi.retrieval.semantic import parse_semantic_context

    context = parse_semantic_context({"raw_query": "cholesterol", "host_expansions": ["LDL cholesterol"]})
    with scoped(operation, trait_query_limit=1, min_trait_overlap_tokens=2):
        assert _semantic_trait_queries(context, "cholesterol") == ["cholesterol"]
        assert _phenotype_match("plasma cholesterol", ["serum cholesterol"])["score"] == 0
    assert _semantic_trait_queries(context, "cholesterol") == ["cholesterol", "ldl cholesterol"]
    assert _phenotype_match("plasma cholesterol", ["serum cholesterol"])["score"] > 0


def test_import_requires_requested_verified_context_count(tmp_path):
    table = tmp_path / "context.tsv"
    table.write_text("symbol\tcell line\tscore\nEGFR\tA549\t2\n")
    params = {"table": str(table), "context": "A549 screen", "genes": ["EGFR"], "cell_line": "A549"}
    operation = "functional_genomics.import_perturbation_table"
    for required, count in [(1, 1), (2, 0), (1, 1)]:
        result = call_operation(operation, {**params, "min_verified_context_matches": required})
        assert len(result["direct_perturbation_source_records"]) == count
