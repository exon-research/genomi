"""Exercise catalog validation through the registered operations and source-prior panel."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from genomi.capabilities.gwas.gwas import compare
from genomi.operations import call_operation
from tests.support.capabilities.gwas import _v2_association, _variant_association


def _page(*rows, **metadata):
    return {"_embedded": {"associations": list(rows)}, "page": metadata}


def _call(replies, *, genes=False, **params):
    def fetch(url, **kwargs):
        if "/efo-traits?" in url:
            return {"_embedded": {"efo_traits": []}}
        query = parse_qs(urlsplit(url).query)
        return replies[query["mapped_gene" if genes else "rs_id"][0]]

    with patch.object(compare, "_fetch_json", side_effect=fetch):
        operation = "gwas.compare_gene_associations" if genes else "gwas.compare_variant_associations"
        return call_operation(operation, {
            "phenotype": "height", "genes" if genes else "variants": list(replies), **params,
        })


_GENE_HIT = _v2_association("height", "GENEY", 1e-9, "10")
_UNRELATED = _v2_association("weight", "GENEX", 1e-9, "11")
_HIT = _variant_association("rs123", "height", 1e-9, "rs123-T", "GENEX", "GCST12", "12")


@pytest.mark.parametrize("failed", [
    {"error": "service down"},
    _page({**_UNRELATED, "mapped_genes": []}),
    _page(_GENE_HIT),
    _page({**_UNRELATED, "p_value": -0.05}),
    _page(_UNRELATED, totalElements=8, totalPages=1),
    _page(_UNRELATED, totalElements=8),
    _page(_UNRELATED, totalElements=8, totalPages=2, size=4),
    _page(_UNRELATED, _UNRELATED, totalElements=2, totalPages=1),
    _page(_UNRELATED, number=1, totalPages=1),
    _page({**_UNRELATED, "loci": 5}),
    _page({**_UNRELATED, "study": {"publicationInfo": {"error": "missing"}}}),
])
def test_gene_panel_distinguishes_unread_from_empty_and_ranked_candidates(failed) -> None:
    result = _call({"GENEX": failed, "GENEY": _page(_GENE_HIT), "GENEZ": _page()}, genes=True)
    assert result["unmatched_candidates"] == ["GENEZ"]
    assert result["top_observed_candidate"] == "GENEY"
    assert result["source_result"]["errors"][0]["gene"] == "GENEX"
    assert result["source_result"]["coverage"]["answerability_counts"]["source_unavailable"] == 1
    assert result["evidence_envelope"]["coverage"]["unavailable_sources"] == ["gwas_catalog"]


def test_gene_panel_keeps_clean_empty_candidates_even_without_a_ranking() -> None:
    result = _call({"GENEX": _page(_UNRELATED), "GENEY": _page(totalElements=0, totalPages=0)}, genes=True)
    assert result["coverage_state"] == "in_scope_empty"
    assert result["unmatched_candidates"] == ["GENEX", "GENEY"]
    assert result["source_result"]["errors"] == []


def test_full_first_page_is_valid_for_a_bounded_gene_query() -> None:
    reply = _page(_GENE_HIT, totalElements=2, totalPages=2, size=1, number=0)
    result = _call({"GENEY": reply}, genes=True, association_limit=1)
    assert result["top_observed_candidate"] == "GENEY"
    assert result["source_result"]["errors"] == []


@pytest.mark.parametrize("fields", [
    {"snp_allele": [{"rs_id": "rs998"}]},
    {"snp_effect_allele": ["rs998-T"]},
    {"snp_effect_allele": ["rs1234-T"], "snp_allele": [{"rs_id": "rs1234"}]},
    {"snp_allele": [{"error": "lookup failed"}]},
    {"snp_allele": [None]},
    {"snp_allele": [], "snp_effect_allele": []},
    {"mapped_genes": [{"error": "not available"}]},
    {"efo_traits": [{"errors": ["timeout"]}]},
    {"snp_allele": [{"rs_id": "rs123", "effect_allele": {"error": "timeout"}}]},
    {"beta": {"error": "timeout"}},
    {"_links": {"self": {"href": {"error": "timeout"}}}},
    {"reported_trait": [{"nested": "height"}]},
    {"p_value": -0.05}, {"p_value": 1.1}, {"p_value": True}, {"p_value": float("nan")},
    {"p_value": float("inf")}, {"p_value": "unreadable"},
    {"p_value": None, "pvalue_mantissa": None, "pvalue_exponent": None},
    {"p_value": 0, "pvalue_mantissa": -1},
    {"p_value": 0, "pvalue_mantissa": 2, "pvalue_exponent": 1},
    {"p_value": 0, "pvalue_exponent": -2.5},
])
def test_invalid_variant_record_cannot_outrank_a_readable_association(fields) -> None:
    invalid = {**_HIT, "association_id": 14, **fields}
    result = _call({"rs123": _page(invalid, _HIT)})
    assert result["summary"]["matched_association_count"] == 1
    assert result["top_association"]["association_id"] == "12"
    assert result["errors"][0]["variant"] == "rs123"
    assert result["evidence_envelope"]["coverage"]["unavailable_sources"] == ["gwas_catalog"]


@pytest.mark.parametrize("reply", [
    {"_embedded": {"associations": [], "error": "timeout"}},
    {"_embedded": {"associations": [], "errors": [{"message": "failure"}]}},
    _page(error="timeout", totalElements=0),
    {"status": 503, "_embedded": {"associations": []}},
    _page(totalPages=1, number=True),
    _page(totalElements=0, size="invalid"),
    _page({**_HIT, "snp_allele": [{"rs_id": "rs999"}], "snp_effect_allele": ["rs999-T"]}),
])
def test_unread_variant_response_is_not_a_clean_negative_or_positive(reply) -> None:
    result = _call({"rs123": reply})
    assert result["coverage_state"] == "source_unavailable"
    assert result["evidence_envelope"]["finding_state"] == "not_assessed"
    assert result["unmatched_candidates"] == []


def test_short_page_retains_the_readable_hit_and_discloses_the_gap() -> None:
    result = _call({"rs123": _page(_HIT, totalElements=5, totalPages=1)})
    assert result["top_observed_candidate"] == "rs123"
    assert result["errors"][0]["variant"] == "rs123"
    assert result["evidence_envelope"]["coverage"]["unavailable_sources"] == ["gwas_catalog"]


def test_multi_variant_record_preserves_its_underflow_value_and_all_named_alleles() -> None:
    row = {
        **_HIT, "p_value": 0.0, "pvalue_mantissa": 2, "pvalue_exponent": -400,
        "snp_allele": [{"rs_id": "rs998"}, {"rs_id": "rs123"}],
        "snp_effect_allele": ["rs998-A", "rs123-T"],
    }
    result = _call({"rs123": _page(row, totalElements=1, totalPages=1)})
    assert result["errors"] == []
    assert result["top_association"]["pvalue"] == "2e-400"
    assert result["top_association"]["effect_alleles"] == ["rs123-T", "rs998-A"]


def test_upper_pvalue_bound_with_only_structured_snp_identity_is_readable() -> None:
    row = {**_HIT, "p_value": 1, "pvalue_mantissa": 1, "pvalue_exponent": 0, "snp_effect_allele": []}
    result = _call({"rs123": _page(row)})
    assert result["errors"] == []
    assert result["top_association"]["pvalue"] == 1


def test_primary_numeric_pvalue_is_the_one_used_in_the_finding_and_ranking() -> None:
    row = {**_HIT, "p_value": 1.25e-9}
    result = _call({"rs123": _page(row)})
    assert result["top_association"]["pvalue"] == 1.25e-9
    assert "p-value 1.25e-9" in result["top_association"]["finding"]


def test_nested_trait_error_does_not_turn_an_empty_fallback_into_an_unmatched_gene() -> None:
    def fetch(url, **kwargs):
        if "/efo-traits?" in url:
            return {"_embedded": {"efo_traits": [], "errors": ["unavailable"]}}
        return _page()

    with patch.object(compare, "_fetch_json", side_effect=fetch):
        result = call_operation("gwas.compare_gene_associations", {"genes": ["GENEX"], "phenotype": "height"})
    assert result["coverage_state"] == "source_unavailable"
    assert result["unmatched_candidates"] == []


@pytest.mark.parametrize("page_counts", [{"total_pages": 2}, {}])
def test_catalog_json_pages_follow_counts_and_keep_the_reported_pvalue(page_counts) -> None:
    requests = []

    def fetch(url, **kwargs):
        requests.append(url)
        if "/efo-traits?" in url:
            return {"content": [], "page": {"size": 10, "total_elements": 0, "total_pages": 0, "number": 0}}
        number = int(parse_qs(urlsplit(url).query).get("page", ["0"])[0])
        row = {**_HIT, "p_value": 3.02e-18, "pvalue_mantissa": 3, "pvalue_exponent": -18}
        if not number:
            row = {**_HIT, "association_id": 11, "reported_trait": ["weight"], "efo_traits": []}
        return {"content": [row], "page": {"size": 1, "total_elements": 2, "number": number, **page_counts}}

    with patch.object(compare, "_fetch_json", side_effect=fetch):
        result = call_operation("gwas.compare_variant_associations", {"phenotype": "height", "variants": ["rs123"]})
    assert result["errors"] == []
    assert result["top_association"]["pvalue"] == 3.02e-18
    assert any("page=1" in url for url in requests)


def test_changing_catalog_totals_cannot_establish_a_clean_negative() -> None:
    def fetch(url, **kwargs):
        if "/efo-traits?" in url:
            return {"_embedded": {"efo_traits": []}}
        number = int(parse_qs(urlsplit(url).query).get("page", ["0"])[0])
        row = {**_HIT, "association_id": 10 + number, "reported_trait": ["weight"], "efo_traits": []}
        total = 2 if number == 0 else 3
        return _page(row, totalElements=total, totalPages=total, size=1, number=number)

    with patch.object(compare, "_fetch_json", side_effect=fetch):
        result = call_operation("gwas.compare_variant_associations", {"phenotype": "height", "variants": ["rs123"]})
    assert result["coverage_state"] == "source_unavailable"
    assert result["unmatched_candidates"] == []
    assert result["errors"][0]["variant"] == "rs123"


def test_catalog_json_trait_search_and_gene_results() -> None:
    def fetch(url, **kwargs):
        if "/efo-traits?" in url:
            rows = [{"efo_id": "EFO_0004340", "efo_trait": "height"}]
        else:
            assert "efo_id=EFO_0004340" in url
            rows = [_GENE_HIT]
        return {"content": rows, "page": {"size": 10, "total_elements": 1, "total_pages": 1, "number": 0}}

    with patch.object(compare, "_fetch_json", side_effect=fetch):
        result = call_operation("gwas.compare_gene_associations", {"genes": ["GENEY"], "phenotype": "height"})
    assert result["source_result"]["errors"] == []
    assert result["top_observed_candidate"] == "GENEY"


@pytest.mark.parametrize("reply", [
    {"content": [], "page": {"total_elements": 1}},
    {"content": [], "page": {"total_elements": False}},
    {"content": [], "page": {"total_elements": 0, "totalElements": 2}},
    {"content": [_HIT], "_embedded": {"associations": []}, "page": {"total_elements": 0}},
    {"content": None, "page": {"total_elements": 0}},
    {"content": []},
])
def test_inconsistent_catalog_json_pages_cannot_establish_absence(reply) -> None:
    result = _call({"rs123": reply})
    assert result["coverage_state"] == "source_unavailable"
    assert result["unmatched_candidates"] == []
