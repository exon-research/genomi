import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest

from genomi.retrieval import hybrid, index
from genomi.retrieval.hybrid import RetrievalDocument, RetrievalHit, RetrievalQuery


def build_index(tmp_path, documents):
    path = tmp_path / "catalog.sqlite"
    index.refresh_index(path, source="catalog", scope="public", documents=documents, field_weights={"title": 1})
    return path


def search_catalog(tmp_path, backend, documents, **options):
    if backend == "persistent":
        return index.search_index(build_index(tmp_path, documents), **options)
    if backend == "python":
        with patch.object(sqlite3, "connect", side_effect=sqlite3.OperationalError("cannot open database")):
            return hybrid.search(documents=documents, field_weights={"title": 1}, **options)
    return hybrid.search(documents=documents, field_weights={"title": 1}, **options)


@pytest.mark.parametrize("backend", ["persistent", "memory", "python"])
def test_late_match_wins_weighted_fusion_even_on_a_one_hit_page(tmp_path, backend):
    documents = [
        *(RetrievalDocument(f"oak-{i}", {"title": "oak"}, {}) for i in range(51)),
        *(RetrievalDocument(f"ash-{i}", {"title": "ash"}, {}) for i in range(53)),
        RetrievalDocument("both", {"title": "oak ash"}, {"tags": ["oak", "ash"]}),
        RetrievalDocument("other", {"title": "elm"}, {}),
    ]
    queries = iter([RetrievalQuery("oak", "raw"), RetrievalQuery("ash", "expanded", 0.9)])
    result = search_catalog(tmp_path, backend, documents, queries=queries, limit=1)

    hit, = result["hits"]
    assert hit.doc_id == "both"
    assert hit.payload == {"tags": ["oak", "ash"]}
    raw_share, expanded_share = 1 / (60 + 52), 0.9 / (60 + 54)
    assert hit.score == pytest.approx(raw_share + expanded_share)
    expanded, raw = hit.streams
    assert (expanded["stream"], expanded["rank"]) == ("expanded", 54)
    assert (raw["stream"], raw["rank"]) == ("raw", 52)
    assert expanded["rrf_contribution"] == pytest.approx(expanded_share)
    assert raw["rrf_contribution"] == pytest.approx(raw_share)
    assert expanded["raw_score"] > 0 and raw["raw_score"] > 0
    diagnostics = result["diagnostics"]
    assert diagnostics["candidate_count"] == 106
    assert diagnostics["matched_count"] == 105
    assert diagnostics["stream_count"] == 2
    assert diagnostics["fts5"] is (backend != "python")


@pytest.mark.parametrize("backend", ["persistent", "memory"])
def test_facets_precede_ranking_and_fused_ties_use_document_id(tmp_path, backend):
    eligible = {"kind": ["map:city"], "status": ["current"]}
    documents = [
        RetrievalDocument("z", {"title": "harbor"}, {}, eligible),
        *(RetrievalDocument(str(i), {"title": "harbor"}, {}, {"kind": ["map:city"]}) for i in range(60)),
        RetrievalDocument("b", {"title": "harbor"}, {}, eligible),
        RetrievalDocument("a", {"title": "river"}, {}, eligible),
        RetrievalDocument("unrelated", {"title": "park"}, {}, eligible),
        RetrievalDocument("outside", {"title": "river"}, {}, {"status": ["current"]}),
    ]
    result = search_catalog(
        tmp_path, backend, documents,
        queries=[RetrievalQuery("harbor", "raw"), RetrievalQuery("river", "expanded")],
        required_facets={"kind": ["town", " MAP_CITY "], "status": ["CURRENT"]}, limit=3,
    )
    assert [(hit.doc_id, hit.streams[0]["rank"]) for hit in result["hits"]] == [("a", 1), ("z", 1), ("b", 2)]
    assert result["diagnostics"]["candidate_count"] == 4
    assert result["diagnostics"]["matched_count"] == 3


@pytest.mark.parametrize("stale", [False, True])
def test_filtered_snapshot_pages_count_all_matches_and_sample_the_current_selection(tmp_path, stale):
    path = build_index(tmp_path, [
        RetrievalDocument(key, {"title": title}, {}, {"color": [color]})
        for key, title, color in [
            ("z", "oak", "red"), ("b", "oak", "blue"), ("a", "oak", "red"),
            ("c", "oak", "red"), ("d", "elm", "red"),
        ]
    ])
    if stale:
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("update retrieval_fts set title = 'outdated'")

    query = RetrievalQuery("oak", "tree", sample_size=2)
    with index.open_index(path) as snapshot:
        red = snapshot.search(queries=[query], required_facets={"color": ["red"]}, limit=1)
        blue = snapshot.search(queries=[query], required_facets={"color": ["blue"]}, limit=1)

    assert [hit.doc_id for hit in red["hits"]] == ["z"]
    assert red["stream_samples"] == {"tree": ["z", "a"]}
    assert red["diagnostics"]["candidate_count"] == 4
    assert red["diagnostics"]["matched_count"] == 3
    assert [hit.doc_id for hit in blue["hits"]] == ["b"]
    assert blue["stream_samples"] == {"tree": ["b"]}
    assert blue["diagnostics"]["matched_count"] == 1


def test_blank_queries_browse_filtered_catalog_in_source_order(tmp_path):
    path = build_index(tmp_path, [
        RetrievalDocument("excluded", {"title": "oak"}, {}),
        RetrievalDocument("z", {"title": "ash"}, {"n": 1}, {"kind": ["tree"]}),
        RetrievalDocument("a", {"title": "oak"}, {"n": 2}, {"kind": ["tree"]}),
    ])
    result = index.search_index(
        path, queries=[RetrievalQuery("  ", "blank"), RetrievalQuery("oak", "ignored", 0)],
        required_facets={"kind": ["tree"]}, limit=1,
    )
    assert result["hits"] == [RetrievalHit("z", {"n": 1}, 0.0, ())]
    assert result["diagnostics"] == {
        "model": "catalog_slice", "candidate_count": 2, "matched_count": 2, "stream_count": 0, "fts5": None,
    }


def test_ranked_page_joins_payloads_across_sqlite_parameter_batches(tmp_path):
    ids = ["k", "b", "r", "a", "z", "c"]
    path = build_index(tmp_path, [RetrievalDocument(key, {"title": "oak"}, {"name": key}) for key in ids])
    with index.open_index(path) as snapshot:
        snapshot.connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 2)
        result = snapshot.search(queries=[RetrievalQuery("oak", "raw")], limit=5)
    assert result["diagnostics"]["matched_count"] == len(ids)
    assert [(hit.doc_id, hit.payload["name"]) for hit in result["hits"]] == [(key, key) for key in ids[:5]]


@pytest.mark.parametrize("titles", [[], ["oak", "ash"]])
def test_no_hits_report_the_size_of_the_searched_catalog(tmp_path, titles):
    path = build_index(tmp_path, [RetrievalDocument(title, {"title": title}, {}) for title in titles])
    result = index.search_index(path, queries=[RetrievalQuery("elm", "raw")])
    assert result["hits"] == []
    assert result["diagnostics"]["candidate_count"] == len(titles)
    assert result["diagnostics"]["matched_count"] == 0
    assert result["diagnostics"]["stream_count"] == 0


def test_empty_lexical_probe_replays_all_selected_fields_when_python_stems_can_match(tmp_path):
    selected = {"group": ["included"]}
    path = build_index(tmp_path, [
        RetrievalDocument("other", {"title": "body"}, {}),
        RetrievalDocument("z", {"title": "bodies"}, {"rank": 2}, selected),
        RetrievalDocument("a", {"title": "bodies"}, {"rank": 1}, selected),
        RetrievalDocument("plain", {"title": "report"}, {}, selected),
    ])
    params = dict(queries=[RetrievalQuery("body", "raw", sample_size=2)], required_facets=selected, limit=1)
    lexical = index.search_index(path, **params)
    assert lexical["diagnostics"]["fts5"] is True
    assert lexical["diagnostics"]["matched_count"] == 0
    with patch.object(hybrid, "connect_sqlite", side_effect=sqlite3.OperationalError("unavailable")):
        replayed = index.search_index(path, **params)
    assert replayed["diagnostics"]["fts5"] is False
    assert replayed["diagnostics"]["candidate_count"] == 3
    assert replayed["diagnostics"]["matched_count"] == 2
    assert replayed["stream_samples"] == {"raw": ["a", "z"]}
    assert [hit.payload for hit in replayed["hits"]] == [{"rank": 1}]


def test_cancelled_fts_query_propagates_the_sqlite_interrupt(monkeypatch):
    connect = hybrid.connect_sqlite

    def interrupt(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_progress_handler(lambda: 1, 1)
        return connection

    monkeypatch.setattr(hybrid, "connect_sqlite", interrupt)
    with pytest.raises(sqlite3.OperationalError) as error:
        hybrid.search(
            documents=[RetrievalDocument("record", {"title": "body"}, {})],
            queries=[RetrievalQuery("body", "raw")], field_weights={"title": 1},
        )
    assert error.value.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT


@pytest.mark.parametrize("fts", ["ready", "missing", "stale"])
def test_search_matches_original_and_stem_even_if_full_text_index_needs_rebuilding(tmp_path, fts):
    path = build_index(tmp_path, [
        RetrievalDocument("singular", {"title": "city"}, {}),
        RetrievalDocument("plural", {"title": "cities"}, {}),
        RetrievalDocument("other", {"title": "citizen"}, {}),
    ])
    with closing(sqlite3.connect(path)) as connection, connection:
        if fts == "missing":
            connection.execute("drop table retrieval_fts")
        elif fts == "stale":
            connection.execute("update retrieval_fts set title = 'outdated'")

    result = index.search_index(path, queries=[RetrievalQuery("cities", "raw")])
    assert {hit.doc_id for hit in result["hits"]} == {"singular", "plural"}
    model = "persistent_sqlite_fts5_bm25_rrf_v1" if fts == "ready" else "hybrid_bm25_rrf_v1"
    assert result["diagnostics"]["model"] == model
    assert result["diagnostics"]["index_path"] == str(path)
    assert result["diagnostics"]["persistent_index"] is True
    assert result["diagnostics"]["matched_count"] == 2


@pytest.mark.parametrize(("fields", "query"), [
    ('{"title":"CITY"}', "cities"),
    ('{"title":"cities"}', "cities"),
    ('{"title":"café"}', "cafe"),
    (r'{"title":"f\u006frest"}', "forests"),
    ('{"title":["FOREST"]}', "forest"),
    ('{"title":123}', "123"),
    ('{"other":"Treetops"}', "tree"),
])
def test_filtered_search_recovers_stale_fields_and_samples_beyond_the_page(tmp_path, fields, query):
    selected = {"kind": ["selected"]}
    path = build_index(tmp_path, [
        RetrievalDocument("outside", {"title": query}, {}),
        RetrievalDocument("z", {"title": "old"}, {"name": "first"}, selected),
        RetrievalDocument("a", {"title": "old"}, {"name": "second"}, selected),
        RetrievalDocument("b", {"title": "other"}, {}, selected),
    ])
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("update retrieval_documents set fields_json = ? where doc_id in ('z', 'a')", (fields,))

    result = index.search_index(
        path, queries=[RetrievalQuery(query, "raw", sample_size=2)], required_facets=selected, limit=1,
    )
    hit, = result["hits"]
    assert (hit.doc_id, hit.payload, hit.score) == ("z", {"name": "first"}, 1 / 61)
    assert hit.streams == ({"stream": "raw", "rank": 1, "raw_score": 1e-6, "rrf_contribution": 1 / 61},)
    assert result["stream_samples"] == {"raw": ["z", "a"]}
    assert result["diagnostics"] == {
        "model": "hybrid_bm25_rrf_v1", "index_path": str(path), "persistent_index": True,
        "candidate_count": 3, "matched_count": 2, "stream_count": 1, "fts5": True,
    }


def test_failed_refresh_keeps_the_complete_previous_catalog(tmp_path):
    original = [
        RetrievalDocument("first", {"title": "original"}, {"version": 1}, {"tags": ["a"]}),
        RetrievalDocument("second", {"title": "original"}, {"version": 1}, {"tags": ["b"]}),
    ]
    path = build_index(tmp_path, original)
    metadata = index.read_metadata(path)
    duplicate = RetrievalDocument("duplicate", {"name": "replacement"}, {})
    with pytest.raises(sqlite3.IntegrityError):
        index.refresh_index(
            path, source="catalog", documents=[duplicate, duplicate], field_weights={"name": 1},
            scope="public", provenance={"edition": 2},
        )

    assert index.read_metadata(path) == metadata
    assert index.load_documents(path) == original
    result = index.search_index(path, queries=[RetrievalQuery("original", "query")])
    assert [hit.doc_id for hit in result["hits"]] == ["first", "second"]
    assert result["diagnostics"]["fts5"] is True


def test_search_reads_one_snapshot_during_refresh(tmp_path):
    path = tmp_path / "catalog.sqlite"

    def publish(titles):
        index.refresh_index(
            path, source="catalog", scope="public", field_weights={"title": 1},
            documents=[
                RetrievalDocument(str(i), {"title": title}, {"name": title})
                for i, title in enumerate(titles)
            ],
        )

    query = RetrievalQuery("first", "title")

    def queries():
        publish(["second", "first"])
        yield query

    publish(["first", "second"])
    (before,) = index.search_index(path, queries=queries())["hits"]
    (after,) = index.search_index(path, queries=[query])["hits"]
    assert (before.doc_id, before.payload) == ("0", {"name": "first"})
    assert (after.doc_id, after.payload) == ("1", {"name": "first"})


def test_equivalent_queries_keep_both_weights_and_tied_rows_in_input_order():
    result = hybrid.search(
        documents=[
            RetrievalDocument("b", {"body": "cafe"}, {}),
            RetrievalDocument("z", {'source "title"': "café"}, {}),
            RetrievalDocument("a", {'source "title"': "cafe"}, {}),
        ],
        queries=[
            RetrievalQuery("CAFES", "query"),
            RetrievalQuery("absent", "missing"),
            RetrievalQuery("cafe", "host", 0.25),
        ],
        field_weights={'source "title"': 2.0, "body": 0.5},
        limit=2,
    )
    assert [hit.doc_id for hit in result["hits"]] == ["z", "a"]
    assert result["diagnostics"] == {
        "model": "hybrid_bm25_rrf_v1",
        "stream_count": 2,
        "candidate_count": 3,
        "matched_count": 3,
        "fts5": True,
    }
    for rank, hit in enumerate(result["hits"], start=1):
        host, query = hit.streams
        assert (host["stream"], query["stream"]) == ("host", "query")
        assert host["rank"] == query["rank"] == rank
        assert host["raw_score"] == query["raw_score"] > 0
        assert host["rrf_contribution"] == 0.25 * query["rrf_contribution"]
        assert hit.score == host["rrf_contribution"] + query["rrf_contribution"]


def test_supplied_rank_gaps_survive_restriction_to_catalog_members():
    documents = [RetrievalDocument("listed", {}, {"item": 1})]
    streams = [
        {"stream": "catalog", "ranked": [
            {"doc_id": "external", "rank": 1, "raw_score": 10},
            {"doc_id": "listed", "rank": 7, "raw_score": 2.5},
        ]},
        {"stream": "annotation", "weight": 0.5, "ranked": [
            {"doc_id": "listed", "rank": 17, "raw_score": 0.4},
        ]},
    ]
    hit, = hybrid.fuse_streams(documents, streams, limit=1)
    assert (hit.payload, hit.score) == ({"item": 1}, 1 / 67 + 0.5 / 77)
    assert [(stream["stream"], stream["rank"]) for stream in hit.streams] == [("annotation", 17), ("catalog", 7)]


@pytest.mark.parametrize("weight, winner, rank", [(1.0, "z", 1), (5e-324, "a", 102)])
def test_single_stream_counts_all_matches_and_preserves_fused_ties(tmp_path, weight, winner, rank):
    path = build_index(tmp_path, [
        RetrievalDocument(key, {"title": "record"}, {"key": key})
        for key in ("z", *(f"item-{i}" for i in range(100)), "a")
    ])
    result = index.search_index(path, queries=[RetrievalQuery("record", "raw", weight)], limit=1)
    hit, = result["hits"]
    assert result["diagnostics"]["matched_count"] == 102
    assert (hit.doc_id, hit.payload, hit.streams[0]["rank"]) == (winner, {"key": winner}, rank)


@pytest.mark.parametrize("backend", ["persistent", "memory", "python"])
def test_stream_samples_include_fully_ranked_matches_outside_the_page(tmp_path, backend):
    documents = [
        *(RetrievalDocument(str(i), {"title": "seed"}, {}) for i in range(7)),
        RetrievalDocument("combined", {"title": "seed tree"}, {}),
    ]
    expansion = RetrievalQuery("seed", "expansion", 0.5, sample_size=3)
    result = search_catalog(tmp_path, backend, documents, queries=[expansion], limit=1)
    assert len(result["hits"]) == 1
    assert result["diagnostics"]["matched_count"] == 8
    assert result["stream_samples"] == {"expansion": ["0", "1", "2"]}

    result = search_catalog(
        tmp_path, backend, documents, queries=[expansion, RetrievalQuery("tree", "raw")], limit=1,
    )
    hit, = result["hits"]
    assert hit.doc_id == "combined"
    assert result["stream_samples"] == {"expansion": ["combined", "0", "1"]}
    assert result["diagnostics"]["matched_count"] == 8
