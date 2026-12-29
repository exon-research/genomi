"""A query to one public source returns that source's own records."""

from __future__ import annotations

from unittest import mock

import pytest

from genomi.capabilities.research import source_search
from genomi.operations import OperationError, call_operation

OPERATION = "research.fetch_source_records"


def _answers(*payloads):
    replies = iter(payloads)

    def fetch(base_url, path, *, raw_calls, query=None, **_):
        raw_calls.append({"url": f"{base_url}/{path}", "status": 200, "query": dict(query or {})})
        return next(replies)

    return mock.patch.object(source_search, "fetch_json_with_trace", side_effect=fetch)


def test_pubmed_records_keep_the_source_order_and_identifiers() -> None:
    search = {"esearchresult": {"count": "159", "idlist": ["222", "111"]}}
    summaries = {
        "result": {
            "uids": ["111", "222"],
            "111": {"title": "Second", "source": "Lancet", "pubdate": "2002 Jan 19", "authors": [], "pubtype": ["Journal Article"]},
            "222": {
                "title": "First",
                "fulljournalname": "The Journal",
                "pubdate": "2020",
                "authors": [{"name": f"Author {n}"} for n in range(7)],
                "articleids": [{"idtype": "pubmed", "value": "222"}, {"idtype": "doi", "value": "10.1/x"}],
            },
        }
    }
    with _answers(search, summaries):
        result = call_operation(OPERATION, {"source": "pubmed", "query": "HFE C282Y penetrance", "limit": 2})
    assert result["coverage_state"] == "data_returned"
    assert result["matching_record_count"] == 159
    assert [record["record_id"] for record in result["records"]] == ["PMID:222", "PMID:111"]
    first = result["records"][0]
    assert first["doi"] == "10.1/x"
    assert len(first["authors"]) == 5 and first["author_count"] == 7
    assert first["url"] == "https://pubmed.ncbi.nlm.nih.gov/222/"
    assert result["records"][1]["journal"] == "Lancet"
    assert result["evidence_envelope"]["coverage"]["consulted_sources"] == ["pubmed"]
    assert result["evidence_envelope"]["answer_readiness"] == "scoped_answer_only"
    assert [call["query"].get("term") for call in result["source_calls"]][0] == "HFE C282Y penetrance"


def test_trial_records_carry_status_conditions_and_interventions() -> None:
    study = {
        "protocolSection": {
            "identificationModule": {"nctId": "NCT01234567", "briefTitle": "Iron study"},
            "statusModule": {"overallStatus": "COMPLETED", "startDateStruct": {"date": "2019-03"}},
            "designModule": {"phases": ["PHASE2"]},
            "conditionsModule": {"conditions": ["Hemochromatosis"]},
            "armsInterventionsModule": {"interventions": [{"name": "Phlebotomy"}, {"type": "DRUG"}]},
        }
    }
    with _answers({"totalCount": 144, "studies": [study, {"protocolSection": {}}]}):
        result = call_operation(OPERATION, {"source": "clinicaltrials_gov", "query": "hemochromatosis"})
    assert result["records"] == [
        {
            "record_id": "NCT01234567",
            "title": "Iron study",
            "status": "COMPLETED",
            "phases": ["PHASE2"],
            "conditions": ["Hemochromatosis"],
            "interventions": ["Phlebotomy"],
            "start_date": "2019-03",
            "url": "https://clinicaltrials.gov/study/NCT01234567",
        }
    ]
    assert result["matching_record_count"] == 144
    assert {"parameter": "limit", "value": 10} in [
        {"parameter": item.get("parameter"), "value": item.get("value")} for item in result["defaults_applied"]
    ]


def test_label_records_name_the_product_and_its_sections_not_the_text() -> None:
    label = {
        "set_id": "abc-123",
        "effective_time": "20240105",
        "openfda": {"generic_name": ["CLOPIDOGREL"], "brand_name": ["Plavix"], "manufacturer_name": ["Maker"]},
        "boxed_warning": ["WARNING: text of the warning"],
        "drug_interactions": ["text"],
        "adverse_reactions_table": ["<table>"],
    }
    with _answers({"meta": {"results": {"total": 60}}, "results": [label]}):
        result = call_operation(OPERATION, {"source": "openfda_drug_label", "query": "openfda.generic_name:clopidogrel"})
    (record,) = result["records"]
    assert record["sections"] == ["boxed_warning", "drug_interactions"]
    assert record["generic_names"] == ["CLOPIDOGREL"]
    assert record["url"].endswith("setid=abc-123")
    assert "text of the warning" not in str(result)
    assert "product" not in record


def test_a_label_filed_without_product_names_is_named_from_its_own_product_line() -> None:
    label = {"set_id": "def-456", "spl_product_data_elements": ["Omeprazole Omeprazole MAGNESIUM STEARATE " * 5], "warnings": ["text"]}
    with _answers({"meta": {"results": {"total": 1}}, "results": [label]}):
        (record,) = call_operation(OPERATION, {"source": "openfda_drug_label", "query": "omeprazole"})["records"]
    assert record["product"].startswith("Omeprazole Omeprazole") and len(record["product"]) == 80


def test_no_match_is_an_empty_result_within_the_source() -> None:
    with _answers({"esearchresult": {"count": "0", "idlist": []}}):
        result = call_operation(OPERATION, {"source": "pubmed", "query": "zzqx nothing"})
    assert result["status"] == "completed"
    assert result["coverage_state"] == "in_scope_empty"
    assert result["records"] == []
    assert result["evidence_envelope"]["negative_inference"]["allowed"] is False


@pytest.mark.parametrize("source", sorted(source_search.LIBRARIES))
def test_a_source_that_does_not_answer_is_reported_as_unavailable(source: str) -> None:
    with _answers(None):
        result = call_operation(OPERATION, {"source": source, "query": "anything"})
    assert result["status"] == "source_unavailable"
    assert result["evidence_envelope"]["coverage"]["unavailable_sources"] == [source]
    assert "records" not in result


def test_a_source_outside_the_three_is_refused() -> None:
    with pytest.raises(OperationError) as refused:
        call_operation(OPERATION, {"source": "google_scholar", "query": "anything"})
    assert refused.value.code == "invalid_params"


def test_openfda_terms_must_all_match_unless_the_query_says_otherwise() -> None:
    asked = []

    def fetch(base_url, path, *, raw_calls, query=None, **_):
        asked.append(query["search"])
        raw_calls.append({"url": base_url, "status": 200})
        return {"meta": {"results": {"total": 0}}, "results": []}

    with mock.patch.object(source_search, "fetch_json_with_trace", side_effect=fetch):
        for query in (
            "clopidogrel CYP2C19",
            'openfda.brand_name:"Plavix 75" boxed_warning:CYP2C19',
            "clopidogrel OR prasugrel",
            "openfda.generic_name:(clopidogrel prasugrel)",
        ):
            call_operation(OPERATION, {"source": "openfda_drug_label", "query": query})
    assert asked == [
        "clopidogrel AND CYP2C19",
        'openfda.brand_name:"Plavix 75" AND boxed_warning:CYP2C19',
        "clopidogrel OR prasugrel",
        "openfda.generic_name:(clopidogrel prasugrel)",
    ]


def test_a_query_the_source_refuses_is_out_of_scope_not_an_outage() -> None:
    def fetch(base_url, path, *, raw_calls, **_):
        raw_calls.append({"url": base_url, "status": 400, "error": "HTTP 400"})
        return None

    with mock.patch.object(source_search, "fetch_json_with_trace", side_effect=fetch):
        result = call_operation(OPERATION, {"source": "openfda_drug_label", "query": "boxed_warning:[["})
    assert result["status"] == result["coverage_state"] == "out_of_scope_for_input"
    assert result["evidence_envelope"]["observations"] == {"reason": "query_refused_by_source"}


def test_matches_whose_records_cannot_be_read_are_not_reported_as_no_match() -> None:
    with _answers({"totalCount": 12, "studies": [{"protocolSection": {}}, {"unexpected": True}]}):
        result = call_operation(OPERATION, {"source": "clinicaltrials_gov", "query": "hemochromatosis"})
    assert result["status"] == "source_unavailable"


def test_a_reply_cut_short_on_the_wire_is_an_unavailable_source() -> None:
    import http.client

    from genomi.runtime.http_json import fetch_json_with_trace

    def cut_short(request, timeout):
        raise http.client.IncompleteRead(b"{")

    calls: list[dict] = []
    with mock.patch("genomi.runtime.http_json.time.sleep"):
        assert fetch_json_with_trace("https://example.org", "x", raw_calls=calls, timeout=1, urlopen=cut_short) is None
    assert calls[0]["attempts"] == 2 and "IncompleteRead" in calls[0]["error"]


@pytest.mark.parametrize("search", [
    {"ERROR": "Invalid query", "count": "0", "idlist": []},
    {"errorlist": {"fieldsnotfound": ["fixture"]}, "count": "0", "idlist": []},
    {"idlist": []},
    {"count": "-1", "idlist": []},
    {"count": "1", "idlist": []},
    {"count": "0", "idlist": ["123"]},
    {"count": "1", "idlist": ["not-a-pmid"]},
])
def test_pubmed_failed_search_is_not_an_empty_result(search) -> None:
    with _answers({"esearchresult": search}, {"result": {"123": {"title": "Unexpected record"}}}) as fetch:
        result = call_operation(OPERATION, {"source": "pubmed", "query": "fixture"})

    assert fetch.call_count == 1
    assert result["coverage_state"] == "source_unavailable"
    assert result["evidence_envelope"]["finding_state"] == "not_assessed"


@pytest.mark.parametrize("summary", [
    {"error": "service unavailable", "result": {"123": {"title": "Fixture"}}},
    {"result": {"123": {"uid": "123", "error": "cannot retrieve document"}}},
    {"result": {"123": {"uid": "123"}}},
    {"result": {"123": {"uid": "789", "title": "Another record"}}},
    {"result": {"123": {}}},
    {"result": {}},
])
def test_pubmed_failed_summary_is_not_counted_as_evidence(summary) -> None:
    search = {"esearchresult": {"count": "1", "idlist": ["123"]}}
    with _answers(search, summary):
        result = call_operation(OPERATION, {"source": "pubmed", "query": "fixture"})

    assert result["coverage_state"] == "source_unavailable"
    assert result["evidence_envelope"]["finding_state"] == "not_assessed"
    assert not result.get("records")


def test_pubmed_partial_summary_keeps_only_readable_matches_and_reports_the_gap() -> None:
    search = {"esearchresult": {"count": "47", "idlist": ["123", "456", "789"]}}
    summaries = {"result": {
        "123": {"title": "Readable"},
        "456": {"uid": "456", "error": "temporarily unavailable"},
    }}
    with _answers(search, summaries):
        result = call_operation(OPERATION, {"source": "pubmed", "query": "fixture", "limit": 3})

    assert result["matching_record_count"] == 47
    assert [row["record_id"] for row in result["records"]] == ["PMID:123"]
    envelope = result["evidence_envelope"]
    assert envelope["finding_state"] == "evidence_present"
    assert envelope["coverage"]["unavailable_sources"] == ["pubmed"]
    assert envelope["observations"]["unread_records"] == 2


@pytest.mark.parametrize(("source", "payload"), [
    ("clinicaltrials_gov", {"error": "service unavailable", "studies": [], "totalCount": 0}),
    ("clinicaltrials_gov", {"studies": []}),
    ("openfda_drug_label", {"error": {"message": "service unavailable"}, "results": [], "meta": {"results": {"total": 0}}}),
    ("openfda_drug_label", {"results": [], "meta": {"results": {"total": "unknown"}}}),
])
def test_an_invalid_page_does_not_establish_zero_matches(source, payload) -> None:
    with _answers(payload):
        result = call_operation(OPERATION, {"source": source, "query": "fixture"})
    assert result["coverage_state"] == "source_unavailable"
