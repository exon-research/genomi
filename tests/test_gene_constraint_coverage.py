"""Per-gene source coverage through the GraphQL adapter and the effect operation."""

from unittest.mock import patch

import pytest

from genomi.capabilities.gnomad import gene_constraint
from genomi.operations import call_operation
from tests.test_variant_effect_predictions import MTHFR_CONSTRAINT, OPERATION, _mthfr_rsid_record, _Sources

GENE = MTHFR_CONSTRAINT["gene_id"]
OTHER = "ENSG00000001626"


def _read(reply, genes=(GENE,)):
    with patch.object(gene_constraint, "post_json", return_value=reply):
        return gene_constraint.fetch_gene_constraint(list(genes), genome_build="GRCh38")


def test_not_found_is_distinct_from_an_unread_gene_in_one_query() -> None:
    reply = {
        "data": {"gene_0": MTHFR_CONSTRAINT, "gene_1": None, "gene_2": None},
        "errors": [
            {"path": ["gene_1"], "message": "Gene not found"},
            {"path": ["gene_2"], "message": "Upstream timeout"},
        ],
    }
    result = _read(reply, [GENE, OTHER, "ENSG00000000001"])
    assert result[GENE]["loeuf"] == 0.9173
    assert result[OTHER] == {"coverage_state": "in_scope_empty"}
    assert result["ENSG00000000001"] == {"coverage_state": "source_unavailable"}


@pytest.mark.parametrize("payload", [
    {"data": {}},
    {"data": {"gene_0": {"gene_id": GENE}}},
    {"data": {"gene_0": {"gene_id": GENE, "gnomad_constraint": []}}},
    {"data": {"gene_0": {"gene_id": GENE, "gnomad_constraint": {}}}},
    {"data": {"gene_0": {"gene_id": GENE, "gnomad_constraint": {"pLI": "error"}}}},
    {"data": {"gene_0": {**MTHFR_CONSTRAINT, "gene_id": OTHER}}},
    {"data": {"gene_0": None}, "errors": [{"message": "Maintenance"}]},
    {"data": {"gene_0": None}, "errors": [{"message": "Upstream timeout", "path": ["gene_0"]}]},
    {"data": {"gene_0": MTHFR_CONSTRAINT}, "errors": [{"message": "error", "path": ["gene_0", "gnomad_constraint"]}]},
])
def test_unread_constraint_preserves_other_predictions_and_marks_coverage(payload) -> None:
    with _Sources(by_id=[_mthfr_rsid_record()]), patch.object(gene_constraint, "post_json", return_value=payload):
        result = call_operation(OPERATION, {"variants": [{"rsid": "rs1801133"}]})
    first = result["variant_predictions"][0]
    assert first["predictions"]["alphamissense"]["score"] == 0.6324
    assert first["gene_constraint"] == {"coverage_state": "source_unavailable"}
    coverage = result["evidence_envelope"]["coverage"]
    assert coverage["unavailable_sources"] == ["gnomad"]
    assert "gnomad" not in coverage["consulted_sources"]


def test_batch_failure_preserves_successful_genes_on_both_sides() -> None:
    genes = [f"ENSG{i:011}" for i in range(51)]
    page = {"data": {f"gene_{i}": None for i in range(25)}}
    last = {"data": {"gene_0": {**MTHFR_CONSTRAINT, "gene_id": genes[-1]}}}
    with patch.object(gene_constraint, "post_json", side_effect=[page, TimeoutError(), last]):
        result = gene_constraint.fetch_gene_constraint(genes, genome_build="GRCh38")

    assert result[genes[0]]["coverage_state"] == "in_scope_empty"
    assert result[genes[25]]["coverage_state"] == "source_unavailable"
    assert result[genes[-1]]["loeuf"] == 0.9173


@pytest.mark.parametrize("metrics", [
    {"pLI": -0.1}, {"pLI": 1.01}, {"oe_lof_upper": -0.25},
    {"oe_lof": -0.25}, {"oe_mis": -0.25},
    {"oe_lof_percentile": -1}, {"oe_lof_percentile": 101},
    {"error": "timeout", "pLI": 0.0},
])
def test_invalid_constraint_values_preserve_independent_predictions(metrics) -> None:
    gene = {**MTHFR_CONSTRAINT, "gnomad_constraint": metrics}
    with _Sources(by_id=[_mthfr_rsid_record()], genes={GENE: gene}):
        result = call_operation(OPERATION, {"variants": [{"rsid": "rs1801133"}]})
    first = result["variant_predictions"][0]
    assert first["predictions"]["alphamissense"]["score"] == 0.6324
    assert first["gene_constraint"] == {"coverage_state": "source_unavailable"}
    assert result["evidence_envelope"]["coverage"]["unavailable_sources"] == ["gnomad"]


def test_constraint_bounds_are_specific_to_the_metric_and_the_gene() -> None:
    valid = {
        "gene_id": OTHER,
        "gnomad_constraint": {"pLI": 0.0, "oe_lof_upper": 0.0, "oe_lof_percentile": 0, "oe_mis": 1.4, "mis_z": -2.1},
    }
    invalid = {**MTHFR_CONSTRAINT, "gnomad_constraint": {"pLI": -9, "oe_lof_upper": -2}}
    result = _read({"data": {"gene_0": invalid, "gene_1": valid}}, [GENE, OTHER])
    assert result[GENE] == {"coverage_state": "source_unavailable"}
    assert result[OTHER] == {
        "coverage_state": "data_returned", "pli": 0.0, "loeuf": 0.0, "loeuf_percentile": 0,
        "observed_expected_missense": 1.4, "missense_z": -2.1,
    }


@pytest.mark.parametrize("payload", [
    {"data": {"gene_0": None, "error": "unavailable"}},
    {"data": {"gene_0": {**MTHFR_CONSTRAINT, "errors": ["unavailable"]}}},
    {"data": {"gene_0": {**MTHFR_CONSTRAINT, "mane_select_transcript": {"error": "unavailable"}}}},
])
def test_nested_source_error_cannot_establish_empty_or_verified_constraint(payload) -> None:
    assert _read(payload)[GENE] == {"coverage_state": "source_unavailable"}
