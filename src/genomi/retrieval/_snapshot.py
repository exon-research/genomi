from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cached_property, lru_cache
from itertools import islice
from pathlib import Path
from typing import Any

from ..runtime.parameters.evidence import RANK_CONSTANT
from . import hybrid

JsonObject = dict[str, Any]
FacetLookup = Callable[[Any], bool | str | None]


@dataclass(frozen=True)
class IndexSnapshot:
    connection: sqlite3.Connection
    path: Path

    @cached_property
    def metadata(self) -> JsonObject:
        rows = self.connection.execute("select key, value_json from retrieval_metadata")
        return {str(key): json_loads(value, None) for key, value in rows}

    @cached_property
    def document_count(self) -> int:
        return self.connection.execute("select count(*) from retrieval_documents").fetchone()[0]

    def describe(self, *, default_scope: str = "public") -> JsonObject:
        return index_record(self.path, self.metadata, default_scope=default_scope)

    def documents(self) -> list[hybrid.RetrievalDocument]:
        rows = self.connection.execute(
            "select doc_id, payload_json, fields_json, facets_json from retrieval_documents order by rowid"
        )
        return [
            hybrid.RetrievalDocument(
                doc_id=str(doc_id),
                fields=json_loads(fields, {}),
                payload=json_loads(payload, {}),
                facets=json_loads(facets, {}),
            )
            for doc_id, payload, fields, facets in rows
        ]

    def search(
        self,
        *,
        queries: Iterable[hybrid.RetrievalQuery],
        field_weights: Mapping[str, float] | None = None,
        required_facets: Mapping[str, Sequence[str]] | None = None,
        limit: int = 20,
    ) -> JsonObject:
        if not self.document_count:
            return empty_search(self.path)
        weights = field_weights or self.metadata.get("field_weights") or {}
        filters = hybrid.facet_filters(required_facets)
        query_list = [query for query in queries if query.text and query.text.strip() and query.weight > 0]
        page_size = max(1, int(limit or 20))
        candidates = None
        if filters:
            @lru_cache
            def selected(data: str) -> bool:
                return hybrid.matches_facets(json_loads(data, {}), filters)

            with self._using_facets(selected):
                where = " where facet_lookup(facets_json)"
                if not query_list:
                    return self._browse(page_size, where)
                candidates = dict(self.connection.execute(
                    f"select rowid, doc_id from retrieval_documents{where} order by rowid"
                ))
        elif not query_list:
            return self._browse(page_size)
        count = len(candidates) if candidates is not None else self.document_count
        page_size = min(count, page_size)

        whole = hybrid.whole_word_queries(query_list)
        only_whole = bool(whole) and all(query in whole for query in query_list)
        if only_whole:
            streams, total = [], None
        else:
            try:
                streams, total = self._fts5_streams(query_list, weights, candidates, page_size)
            except sqlite3.Error as exc:
                if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                    raise
                streams = None
            # A whole-word expansion must not mask an empty FTS index that needs recovery.
            if not streams:
                # Document IDs are unique. Replay the selected fields in row order without decoding them twice.
                projection = dict(self._search_fields(candidates))
                corpus = hybrid.RetrievalCorpus(
                    size=count,
                    fields=projection.items,
                    doc_id_at=tuple(projection).__getitem__,
                    payloads=self._payloads,
                )
                fallback = hybrid.rank_corpus(
                    corpus, query_list, weights, limit=page_size, verify_miss=streams is not None,
                )
                fallback["diagnostics"].update(index_path=str(self.path), persistent_index=True)
                return fallback

        if whole:
            streams = hybrid.merge_word_streams(
                query_list, streams, self._search_fields(candidates, non_ascii_only=True), whole, weights,
                corpus_size=count,
            )
        page = hybrid.rank_streams(streams, limit=page_size, payloads=self._payloads)
        return page.result({
            "model": "hybrid_bm25_rrf_v1" if only_whole else "persistent_sqlite_fts5_bm25_rrf_v1",
            "index_path": str(self.path),
            "stream_count": len(streams),
            "candidate_count": count,
            "matched_count": page.matched_count if total is None else total,
            "fts5": not only_whole,
            "persistent_index": True,
        })

    def _browse(self, limit: int, where: str = "") -> JsonObject:
        count = self.document_count
        if where:
            count = self.connection.execute("select count(*) from retrieval_documents" + where).fetchone()[0]
        rows = self.connection.execute(
            f"select doc_id, payload_json from retrieval_documents{where} order by rowid limit ?",
            (min(limit, count),),
        )
        return {
            "hits": [
                hybrid.RetrievalHit(doc_id, json_loads(payload, {}), 0.0, ()) for doc_id, payload in rows
            ],
            "diagnostics": {
                "model": "catalog_slice",
                "stream_count": 0,
                "candidate_count": count,
                "matched_count": count,
                "fts5": None,
            },
        }

    @cached_property
    def _facet_lookup(self) -> ContextVar[FacetLookup]:
        # SQLite cannot replace a function while another cursor is active.
        lookup: ContextVar[FacetLookup] = ContextVar("facet_lookup")
        self.connection.create_function("facet_lookup", 1, lambda key: lookup.get()(key))
        return lookup

    @contextmanager
    def _using_facets(self, lookup: FacetLookup | None) -> Iterator[None]:
        if lookup is None:
            yield
            return
        token = self._facet_lookup.set(lookup)
        try:
            yield
        finally:
            self._facet_lookup.reset(token)

    def _search_fields(
        self, candidates: dict[int, str] | None, *, non_ascii_only: bool = False,
    ) -> Iterator[tuple[str, Mapping[str, str]]]:
        if candidates == {}:
            return

        @lru_cache
        def short_fields(raw: str) -> Mapping[str, str]:
            return json_loads(raw, {})

        where = " where facet_lookup(rowid)" if candidates is not None else ""
        with self._using_facets(candidates.__contains__ if candidates is not None else None):
            rows = self.connection.execute(f"select doc_id, fields_json from retrieval_documents{where} order by rowid")
            for doc_id, fields in rows:
                # JSON can store Unicode literally or in escapes. ASCII rows contribute zero word length.
                if non_ascii_only and isinstance(fields, str) and fields.isascii() and "\\u" not in fields:
                    continue
                short = isinstance(fields, str) and len(fields) <= 256
                yield doc_id, short_fields(fields) if short else json_loads(fields, {})

    def _fts5_streams(
        self,
        queries: list[hybrid.RetrievalQuery],
        weights: Mapping[str, float],
        candidates: dict[int, str] | None,
        page_size: int,
    ) -> tuple[list[hybrid.RankedStream], int | None]:
        if candidates == {}:
            return [], 0
        fields = self.metadata.get("fields") or hybrid.field_order(
            (fields for _, fields in self._search_fields(candidates)), weights,
        )
        args = "".join(f", {float(weights.get(str(field), 1.0))}" for field in fields)
        if candidates is None:
            count = self.document_count
            key = "d.doc_id"
            matches = """
                from retrieval_fts join retrieval_documents d on d.rowid = retrieval_fts.rowid
                where retrieval_fts match ? and d.doc_id <> ''
            """
        else:
            count = len(candidates)
            key = "retrieval_fts.rowid"
            matches = "from retrieval_fts where retrieval_fts match ? and facet_lookup(retrieval_fts.rowid) <> ''"
        statement = (
            f"select {key}, -bm25(retrieval_fts{args}) as score {matches} "
            "order by score desc, retrieval_fts.rowid"
        )
        size = -1
        if len(queries) == 1 and page_size < count:
            # A single stream preserves rank order unless scores tie at the page boundary.
            page_size = min(count, max(page_size, queries[0].sample_size))
            denominator = RANK_CONSTANT.value() + page_size
            weight = float(queries[0].weight)
            if weight * (1.0 / denominator) > weight * (1.0 / (denominator + 1)):
                size = page_size

        def fetch(expression: str) -> list[tuple[str, float]]:
            rows = self.connection.execute(statement + " limit ?", (expression, size))
            if candidates is None:
                return rows.fetchall()
            return [(candidates[rowid], score) for rowid, score in rows]

        with self._using_facets(candidates.get if candidates is not None else None):
            streams = hybrid.match_streams(queries, fetch)
            total = None
            if streams and size == len(streams[0].rows):
                expression = hybrid.fts_query(queries[0].text)
                total = self.connection.execute("select count(*) " + matches, (expression,)).fetchone()[0]
        return streams, total

    def _payloads(self, ids: Set[str]) -> dict[str, JsonObject]:
        payloads = {}
        size = self.connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
        remaining = iter(ids)
        while batch := tuple(islice(remaining, size)):
            placeholders = ",".join("?" for _ in batch)
            rows = self.connection.execute(
                f"select doc_id, payload_json from retrieval_documents where doc_id in ({placeholders})", batch,
            )
            payloads.update((doc_id, json_loads(payload, {})) for doc_id, payload in rows)
        return payloads


def index_record(path: Path, metadata: JsonObject, *, default_scope: str) -> JsonObject:
    return {
        "index_path": str(path),
        "exists": path.exists(),
        "source": metadata.get("source") or path.stem,
        "scope": metadata.get("scope") or default_scope,
        "document_count": metadata.get("document_count", 0),
        "generated_at": metadata.get("generated_at"),
        "provenance": metadata.get("provenance") or {},
    }


def empty_search(db_path: Path) -> JsonObject:
    return {
        "hits": [],
        "diagnostics": {
            "model": "persistent_sqlite_fts5_bm25_rrf_v1",
            "index_path": str(db_path),
            "stream_count": 0,
            "candidate_count": 0,
            "matched_count": 0,
            "fts5": None,
        },
    }


def json_loads(value: object, default: Any) -> Any:
    if not isinstance(value, str) or not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default
