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
