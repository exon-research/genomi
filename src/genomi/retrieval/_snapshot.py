from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Any

from ..runtime.parameters.evidence import RANK_CONSTANT
from . import hybrid

JsonObject = dict[str, Any]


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
        candidates = self._facet_ids(filters) if filters else None
        count = len(candidates) if candidates is not None else self.document_count
        query_list = [query for query in queries if query.text and query.text.strip() and query.weight > 0]
        page_size = min(count, max(1, int(limit or 20)))
        if not query_list:
            return self._browse(candidates, count, page_size)

        try:
            streams, total = self._fts5_streams(query_list, weights, candidates, page_size)
        except sqlite3.Error as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                raise
            streams = []
        if not streams:
            fallback = hybrid.search(
                documents=self._search_documents(candidates),
                queries=query_list,
                field_weights=weights,
                limit=page_size,
            )
            hits = fallback["hits"]
            payloads = self._payloads([hit.doc_id for hit in hits])
            fallback["hits"] = [
                hybrid.RetrievalHit(hit.doc_id, payloads[hit.doc_id], hit.score, hit.streams)
                for hit in hits
            ]
            fallback["diagnostics"].update(index_path=str(self.path), persistent_index=True)
            return fallback

        page = hybrid.rank_streams(streams, limit=page_size, payloads=self._payloads)
        return page.result({
            "model": "persistent_sqlite_fts5_bm25_rrf_v1",
            "index_path": str(self.path),
            "stream_count": len(streams),
            "candidate_count": count,
            "matched_count": page.matched_count if total is None else total,
            "fts5": True,
            "persistent_index": True,
        })

    def _browse(self, candidates: list[str] | None, count: int, limit: int) -> JsonObject:
        if candidates is None:
            rows = self.connection.execute(
                "select doc_id from retrieval_documents order by rowid limit ?", (limit,),
            )
            candidates = [doc_id for doc_id, in rows]
        ids = candidates[:limit]
        payloads = self._payloads(ids)
        return {
            "hits": [hybrid.RetrievalHit(doc_id, payloads[doc_id], 0.0, ()) for doc_id in ids],
            "diagnostics": {
                "model": "catalog_slice",
                "stream_count": 0,
                "candidate_count": count,
                "matched_count": count,
                "fts5": None,
            },
        }

    def _facet_ids(self, filters: dict[str, set[str]]) -> list[str]:
        @lru_cache
        def selected(data: str) -> bool:
            return hybrid.matches_facets(json_loads(data, {}), filters)

        rows = self.connection.execute("select doc_id, facets_json from retrieval_documents order by rowid")
        return [doc_id for doc_id, data in rows if selected(data)]

    def _search_documents(self, candidates: list[str] | None) -> list[hybrid.RetrievalDocument]:
        if candidates == []:
            return []
        allowed = set(candidates) if candidates is not None else None
        rows = self.connection.execute("select doc_id, fields_json from retrieval_documents order by rowid")
        return [
            hybrid.RetrievalDocument(doc_id, json_loads(fields, {}), {})
            for doc_id, fields in rows if allowed is None or doc_id in allowed
        ]

    def _fts5_streams(
        self,
        queries: list[hybrid.RetrievalQuery],
        weights: Mapping[str, float],
        candidates: list[str] | None,
        page_size: int,
    ) -> tuple[list[hybrid.RankedStream], int | None]:
        if candidates == []:
            return [], 0
        allowed = set(candidates) if candidates is not None else None
        fields = self.metadata.get("fields") or hybrid.field_order(
            (doc.fields for doc in self._search_documents(candidates)), weights,
        )
        args = "".join(f", {float(weights.get(str(field), 1.0))}" for field in fields)
        matches = """
            from retrieval_fts join retrieval_documents d on d.rowid = retrieval_fts.rowid
            where retrieval_fts match ? and d.doc_id <> ''
        """
        statement = f"select d.doc_id, -bm25(retrieval_fts{args}) as score {matches} order by score desc, d.rowid"
        size = -1
        if len(queries) == 1 and allowed is None and page_size < self.document_count:
            # A single stream preserves rank order unless scores tie at the page boundary.
            page_size = min(self.document_count, max(page_size, queries[0].sample_size))
            denominator = RANK_CONSTANT.value() + page_size
            weight = float(queries[0].weight)
            if weight * (1.0 / denominator) > weight * (1.0 / (denominator + 1)):
                size = page_size

        def fetch(expression: str) -> list[tuple[str, float]]:
            rows = self.connection.execute(statement + " limit ?", (expression, size))
            return rows.fetchall() if allowed is None else [row for row in rows if row[0] in allowed]

        streams = hybrid.match_streams(queries, fetch)
        total = None
        if streams and size == len(streams[0].rows):
            expression = hybrid.fts_query(queries[0].text)
            total = self.connection.execute("select count(*) " + matches, (expression,)).fetchone()[0]
        return streams, total

    def _payloads(self, ids: list[str]) -> dict[str, JsonObject]:
        payloads = {}
        size = self.connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
        for start in range(0, len(ids), size):
            batch = ids[start:start + size]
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
