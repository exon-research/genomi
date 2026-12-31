"""A GWAS Catalog failure cannot establish absence or turn an error into an association."""

import pytest

from genomi.capabilities.gwas.gwas import compare_gwas_gene_evidence, compare_gwas_variant_evidence
from tests.support.capabilities.gwas import _v2_association, _variant_association


def _compare(reply):
    return compare_gwas_variant_evidence("height", ["rs123"], fetch_json=lambda url: reply)


@pytest.mark.parametrize("reply", [
    {"error": "service down"},
    {"errors": [{"message": "overloaded"}], "_embedded": {"associations": []}},
    None, [], {}, {"_embedded": {}}, {"_embedded": {"associations": {}}},
    {"_embedded": {"associations": [None]}},
    {"_embedded": {"associations": [{"error": "failure", "reported_trait": ["height"]}]}},
    {"_embedded": {"associations": [{"reported_trait": ["height"]}]}},
    {"_embedded": {"associations": [{}]}},
    {"_embedded": {"associations": []}, "page": {"totalElements": "invalid"}},
    {"_embedded": {"associations": []}, "page": {"totalElements": 3}},
    {"page": {"totalElements": 5, "totalPages": 1}},
])
def test_failed_page_never_proves_absence_or_counts_as_evidence(reply) -> None:
    result = _compare(reply)
    assert result["coverage_state"] == "source_unavailable"
    assert result["evidence_envelope"]["finding_state"] == "not_assessed"
    assert result["evidence_envelope"]["coverage"]["unavailable_sources"] == ["gwas_catalog"]
    assert result["unmatched_candidates"] == []
    assert result["errors"][0]["variant"] == "rs123"


@pytest.mark.parametrize("reply", [
    {"_embedded": {"associations": []}},
    {"page": {"totalElements": 0, "totalPages": 0}},
])
def test_valid_empty_catalog_page_can_establish_no_matches(reply) -> None:
    result = _compare(reply)
    assert result["coverage_state"] == "in_scope_empty"
    assert result["unmatched_candidates"] == ["rs123"]
    assert result["errors"] == []


def test_partial_reply_marks_an_unread_association_beside_a_readable_one() -> None:
    valid = _variant_association("rs123", "height", 1e-9, "rs123-A", "TEST", "GCST1", "17")
    result = _compare({"_embedded": {"associations": [valid, None]}})
    assert result["coverage_state"] == "data_returned"
    assert result["summary"]["matched_association_count"] == 1
    assert result["errors"][0]["variant"] == "rs123"
    assert result["evidence_envelope"]["coverage"]["unavailable_sources"] == ["gwas_catalog"]


def test_missing_pages_cannot_be_read_as_no_trait_match() -> None:
    unrelated = _variant_association("rs123", "weight", 1e-8, "rs123-C", "TEST", "GCST1", "17")

    def fetch(url):
        if "/efo-traits?" in url:
            return {"_embedded": {"efo_traits": []}}
        return {"_embedded": {"associations": [unrelated]}, "page": {"totalElements": 2, "totalPages": 2}}

    result = compare_gwas_variant_evidence("height", ["rs123"], fetch_json=fetch)
    assert result["coverage_state"] == "source_unavailable"
    assert result["unmatched_candidates"] == []


@pytest.mark.parametrize("second_id, expected", [("17", "source_unavailable"), ("18", "in_scope_empty")])
def test_trait_search_cannot_replace_a_missing_variant_page(second_id, expected) -> None:
    def fetch(url):
        if "/efo-traits?" in url:
            return {"_embedded": {"efo_traits": [{"efo_id": "EFO_0004340", "efo_trait": "height"}]}}
        filtered = "efo_id=" in url
        number = int("page=1" in url)
        association_id = "18" if filtered else ("17", second_id)[number]
        row = _variant_association("rs123", "weight", 1e-8, "rs123-C", "TEST", "GCST1", association_id)
        page = {"size": 1, "number": number, "totalElements": 1 if filtered else 2}
        return {"_embedded": {"associations": [row]}, "page": page}

    result = compare_gwas_variant_evidence("height", ["rs123"], fetch_json=fetch)
    assert result["coverage_state"] == expected
    assert result["unmatched_candidates"] == (["rs123"] if expected == "in_scope_empty" else [])


def test_gene_comparison_identifies_unread_gene_beside_supported_gene() -> None:
    def fetch(url):
        if "/efo-traits?" in url:
            return {"_embedded": {"efo_traits": []}}
        if "mapped_gene=FTO" in url:
            return {"_embedded": {"associations": [_v2_association("height", "FTO", 1e-9, "100")]}}
        return {"error": "unavailable"}

    result = compare_gwas_gene_evidence("height", ["FTO", "MC4R"], fetch_json=fetch)
    rows = {row["candidate_id"]: row for row in result["candidate_matrix"]}
    assert result["top_observed_candidate"] == "FTO"
    assert rows["MC4R"]["answerability"] == "source_unavailable"
    assert result["unmatched_candidates"] == []
    assert result["errors"][0]["gene"] == "MC4R"


def test_failed_trait_search_with_empty_fallback_cannot_rule_out_any_gene() -> None:
    def fetch(url):
        if "/efo-traits?" in url:
            return {"_embedded": {"efo_traits": [{"error": "temporarily unavailable"}]}}
        return {"_embedded": {"associations": []}}

    result = compare_gwas_gene_evidence("height", ["FTO", "MC4R"], fetch_json=fetch)
    assert result["coverage_state"] == "source_unavailable"
    assert result["unmatched_candidates"] == []
