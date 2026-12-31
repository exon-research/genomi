"""Whole non-Latin terms can reach the same records as English queries."""

import json
import sqlite3
from contextlib import closing

import pytest

from genomi.operations import call_operation
from genomi.retrieval import hybrid, index
from genomi.retrieval.hybrid import RetrievalDocument, RetrievalQuery
from tests.test_retrieval import build_index, search_catalog


@pytest.mark.parametrize("mixed", [False, True])
def test_whole_word_scores_include_the_entire_filtered_corpus(tmp_path, mixed):
    docs = [
        RetrievalDocument(key, {"title": title, "body": body}, {"key": key}, {"group": [group]})
        for key, title, body, group in [
            ("escaped", "糖尿病", "内容", "a"),
            ("literal", "文章", "糖尿病 糖尿病", "a"),
            ("long", "报告", "相关 研究 数据 调查 结果 假设 影响", "a"),
            ("ascii", "aspirin", "field", "a"),
            ("empty", "", "", "a"),
            ("other", "糖尿病", "糖尿病", "b"),
        ]
    ]
    path = build_index(tmp_path, docs)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "update retrieval_documents set fields_json=? where doc_id='literal'",
            (json.dumps(docs[1].fields, ensure_ascii=False),),
        )
    terms = [RetrievalQuery("糖尿病", "whole", sample_size=5)]
    if mixed:
        terms.insert(0, RetrievalQuery("aspirin", "raw"))
    weights = {"title": 2.0, "body": 0.75}
    options = dict(queries=terms, field_weights=weights, required_facets={"group": ["a"]}, limit=3)
    actual = index.search_index(path, **options)
    expected = hybrid.search(documents=docs, **options)
    assert actual["diagnostics"]["model"] == ("persistent_sqlite_fts5_bm25_rrf_v1" if mixed else "hybrid_bm25_rrf_v1")
    assert actual["diagnostics"]["fts5"] is mixed
    assert actual["diagnostics"]["stream_count"] == len(terms)
    assert actual["diagnostics"]["candidate_count"] == 5
    assert actual["diagnostics"]["matched_count"] == (3 if mixed else 2)
    assert actual["stream_samples"] == expected["stream_samples"]
    assert [hit.doc_id for hit in actual["hits"]] == [hit.doc_id for hit in expected["hits"]]
    for hit in actual["hits"]:
        if hit.doc_id in {"escaped", "literal"}:
            assert hit == next(row for row in expected["hits"] if row.doc_id == hit.doc_id)


@pytest.mark.parametrize("backend", ["persistent", "memory", "python"])
@pytest.mark.parametrize("joined,part", [("درد\u200cها", "درد"), ("अध्\u200dयाय", "अध्")])
def test_join_controls_inside_words_preserve_the_complete_term(tmp_path, backend, joined, part):
    documents = [
        RetrievalDocument("fragment", {"title": part}, {}),
        RetrievalDocument("joined", {"title": joined}, {}),
        RetrievalDocument("punctuation", {"title": f"\u200d{part}\u200c!"}, {}),
    ]
    result = search_catalog(tmp_path, backend, documents, queries=[RetrievalQuery(joined, "term")])
    assert [hit.doc_id for hit in result["hits"]] == ["joined"]
    result = search_catalog(tmp_path, backend, documents, queries=[RetrievalQuery(part, "term")])
    assert {hit.doc_id for hit in result["hits"]} == {"fragment", "punctuation"}


@pytest.mark.parametrize("backend", ["persistent", "memory", "python"])
@pytest.mark.parametrize("word,equivalent,other", [
    ("πίεση", "πι\u0301εση", "πιεση"),
    ("ΐδιο", "Ϊ\u0301διο", "ιδιο"),
    ("ゲノム", "ケ\u3099ノム", "ケノム"),
    ("당뇨", "당뇨", "당뇨병"),
])
def test_equivalent_whole_words_keep_both_original_records(tmp_path, backend, word, equivalent, other):
    docs = [
        RetrievalDocument(key, {"title": text}, {"title": text})
        for key, text in [("a", word), ("b", equivalent), ("c", other)]
    ]
    for query in (word, equivalent):
        result = search_catalog(
            tmp_path, backend, docs, queries=[RetrievalQuery(query, query, sample_size=2)],
        )
        assert result["diagnostics"]["matched_count"] == 2
        assert result["stream_samples"] == {query: ["a", "b"]}
        assert [hit.payload["title"] for hit in result["hits"]] == [word, equivalent]


@pytest.mark.parametrize("backend", ["persistent", "memory", "python"])
def test_only_complete_non_latin_words_qualify_for_whole_word_search(tmp_path, backend):
    words = ["ＡＢ", "Ａ糖", "糖尿病", "달", "달"]
    result = search_catalog(
        tmp_path, backend,
        [RetrievalDocument(word, {"title": word}, {}) for word in words],
        queries=[RetrievalQuery(word, word) for word in words],
    )
    assert [hit.doc_id for hit in result["hits"]] == ["糖尿病"]


@pytest.mark.parametrize("backend", ["persistent", "memory", "python"])
def test_combining_marks_distinguish_words_before_the_page_is_selected(tmp_path, backend):
    documents = [
        RetrievalDocument(str(i), {"title": word}, {"word": word})
        for i, word in enumerate(["दाल", "दिल", "द ल", "दिल्ली", "दील"])
    ]
    result = search_catalog(
        tmp_path, backend, documents, queries=[RetrievalQuery("दिल", "term", sample_size=5)], limit=1,
    )
    assert result["diagnostics"]["matched_count"] == 1
    assert [hit.payload["word"] for hit in result["hits"]] == ["दिल"]
    assert result["stream_samples"] == {"term": ["1"]}


def test_whole_words_preserve_recovery_of_missing_index_terms(tmp_path):
    path = build_index(tmp_path, [
        RetrievalDocument("a", {"title": "aspirin"}, {}),
        RetrievalDocument("b", {"title": "糖尿病"}, {}),
    ])
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("update retrieval_fts set title='outdated' where rowid=1")
    result = index.search_index(path, queries=[
        RetrievalQuery("aspirin", "raw"), RetrievalQuery("糖尿病", "expanded", 0.7, sample_size=5),
    ], limit=1)
    assert result["diagnostics"]["matched_count"] == 2
    assert [hit.doc_id for hit in result["hits"]] == ["a"]
    assert result["stream_samples"] == {"expanded": ["b"]}


@pytest.mark.parametrize("backend", ["persistent", "memory", "python"])
def test_non_latin_terms_match_complete_words_and_keep_mixed_queries(backend, tmp_path):
    documents = [
        RetrievalDocument(key, {"title": title}, {"title": title})
        for key, title in [
            ("whole", "Report：糖尿病。"),
            ("longer", "糖尿病毒"),
            ("first", "1型糖尿病"),
            ("second", "2型糖尿病"),
            ("mixed", "aspirin 中文"),
            ("latin", "aspirin"),
            ("accent", "an"),
            ("full", "अधिकार"),
            ("same-start", "अध्याय"),
        ]
    ]
    result = search_catalog(tmp_path, backend, documents, queries=[
        RetrievalQuery("糖尿病", "whole"), RetrievalQuery("áñ", "accented"),
    ])
    assert [hit.doc_id for hit in result["hits"]] == ["whole"]

    specific = search_catalog(tmp_path, backend, documents, queries=[RetrievalQuery("2型糖尿病", "raw")])
    assert [hit.doc_id for hit in specific["hits"]] == ["second"]

    marked = search_catalog(tmp_path, backend, documents, queries=[RetrievalQuery("अधिकार", "raw")])
    assert [hit.doc_id for hit in marked["hits"]] == ["full"]

    english = search_catalog(tmp_path, backend, documents, queries=[RetrievalQuery("aspirin", "raw")])
    mixed = search_catalog(tmp_path, backend, documents, queries=[RetrievalQuery("aspirin 糖尿病", "raw")])
    assert [hit.doc_id for hit in english["hits"]] == ["latin", "mixed"]
    assert mixed == english
    combined = search_catalog(tmp_path, backend, documents, queries=[
        RetrievalQuery("aspirin", "raw"), RetrievalQuery("糖尿病", "second"),
    ])
    assert [hit for hit in combined["hits"] if hit.doc_id in {"latin", "mixed"}] == english["hits"]


@pytest.mark.parametrize("backend", ["memory", "python"])
@pytest.mark.parametrize("domain", ["journal", "research"])
def test_host_term_samples_include_non_latin_hits_beyond_the_requested_page(backend, domain, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "public-terms")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    ids = []
    for text in ("aspirin", "Report：中文。", "糖尿病", "糖尿病毒"):
        if domain == "journal":
            result = call_operation("journal.append_entry", {
                "entry_type": "plan", "scope": "project", "content": text,
            })
            ids.append(result["entry"]["entry_id"])
        else:
            result = call_operation("research.record", {"scope": "shared", "payload": {
                "target": {"type": "topic", "topic": "Archive"},
                "source": {"title": "Catalog", "url": "https://example.test/item"},
                "finding": {"text": text},
            }})
            ids.append(result["findings"][0]["finding_id"])
    if backend == "python":
        def unavailable(*args, **kwargs):
            raise sqlite3.OperationalError("Full-text search unavailable")
        monkeypatch.setattr(hybrid, "connect_sqlite", unavailable)
    hints = {"raw_query": "aspirin", "host_expansions": ["中文", "糖尿病", "未找到"]}
    params = {"semantic_context": hints, "limit": 1}
    if domain == "journal":
        page = call_operation("journal.search_entries", {**params, "scope": "project", "text": "aspirin"})
        assert [r["entry_id"] for r in page["entries"]] == ids[:1]
        direct = call_operation("journal.search_entries", {
            "scope": "project", "text": "糖尿病", "semantic_context": {"raw_query": "糖尿病"},
        })
        assert [r["entry_id"] for r in direct["entries"]] == [ids[2]]
        sample_key = "matched_entry_ids"
    else:
        page = call_operation("research.search", {**params, "scope": "shared", "query": "aspirin"})
        assert [r["finding_id"] for r in page["records"]] == ids[:1]
        direct = call_operation("research.search", {"scope": "shared", "query": "糖尿病"})
        assert [r["finding_id"] for r in direct["records"]] == [ids[2]]
        sample_key = "matched_record_ids"
    assert page["retrieval"]["fts5"] is (backend == "memory")
    assert page["retrieval"]["matched_count"] == 3
    terms = page["semantic_context"]
    assert [(m["text"], m[sample_key]) for m in terms["term_matches"]] == [("中文", ids[1:2]), ("糖尿病", ids[2:3])]
    assert terms["term_misses"] == [{"text": "未找到", "status": "miss"}]
