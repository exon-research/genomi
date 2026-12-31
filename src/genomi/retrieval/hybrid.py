from __future__ import annotations

import heapq
import math
import re
import sqlite3
import unicodedata
from collections.abc import Set
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..runtime.parameters.evidence import RANK_CONSTANT
from ..runtime.sqlite_support import connect_sqlite

JsonObject = dict[str, Any]
DocumentFields = Iterable[tuple[str, Mapping[str, str]]]
PagePayloads = Callable[[Set[str]], Mapping[str, JsonObject]]

TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
JOIN_CONTROLS = "\u200c\u200d"
STOPWORDS = {
    "a",
    "about",
    "am",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "can",
    "could",
    "do",
    "does",
    "for",
    "from",
    "go",
    "have",
    "how",
    "i",
    "if",
    "in",
    "is",
    "it",
    "me",
    "my",
    "of",
    "on",
    "or",
    "should",
    "the",
    "to",
    "what",
    "whether",
    "will",
    "with",
}


@dataclass(frozen=True)
class RetrievalDocument:
    doc_id: str
    fields: Mapping[str, str]
    payload: JsonObject
    facets: Mapping[str, Sequence[str]] | None = None


@dataclass(frozen=True)
class RetrievalCorpus:
    """Selected fields can be replayed from the same snapshot for another ranking engine."""

    size: int
    fields: Callable[[], DocumentFields]
    doc_id_at: Callable[[int], str]
    payloads: PagePayloads


@dataclass(frozen=True)
class RetrievalQuery:
    text: str
    stream: str
    weight: float = 1.0
    sample_size: int = 0


@dataclass(frozen=True)
class RetrievalHit:
    doc_id: str
    payload: JsonObject
    score: float
    streams: tuple[JsonObject, ...]


@dataclass(frozen=True)
class RankedPage:
    hits: list[RetrievalHit]
    matched_count: int
    stream_samples: dict[str, list[str]]

    def result(self, diagnostics: JsonObject) -> JsonObject:
        result = {"hits": self.hits, "diagnostics": diagnostics}
        if self.stream_samples:
            result["stream_samples"] = self.stream_samples
        return result


@dataclass(frozen=True)
class RankedStream:
    query: RetrievalQuery
    rows: Sequence[tuple[str, float | None]]
    ranks: Sequence[int] | None = None

    def ranked_rows(self) -> Iterable[tuple[int, tuple[str, float | None]]]:
        if self.ranks is None:
            return enumerate(self.rows, 1)
        return zip(self.ranks, self.rows, strict=True)


def _word_stems(text: object) -> Iterable[tuple[str, str]]:
    for match in TOKEN_RE.finditer(str(text or "").casefold()):
        word = match.group(0)
        stem = _stem(word)
        if len(stem) >= 2 and stem not in STOPWORDS:
            yield word, stem


def tokenize(text: object) -> list[str]:
    return [stem for _, stem in _word_stems(text)]


def _non_latin_words(text: object) -> list[str]:
    value = str(text or "")
    if value.isascii():
        return []
    # Canonical spellings must agree before letter counting. Case folding can decompose accents again.
    folded = unicodedata.normalize("NFC", value).casefold()
    # Marks and internal join controls distinguish whole words from their fragments.
    separated = "".join(
        ch if ch.isalnum() or ch in JOIN_CONTROLS or unicodedata.category(ch).startswith("M") else " "
        for ch in unicodedata.normalize("NFC", folded)
    )
    words = []
    for token in separated.split():
        word = token.strip(JOIN_CONTROLS)
        if word.isascii():
            continue
        letters = [ch for ch in word if ch.isalpha()]
        if len(letters) >= 2 and not any("LATIN " in unicodedata.name(ch, "") for ch in letters):
            words.append(word)
    return words


def search(
    *,
    documents: Iterable[RetrievalDocument],
    queries: Iterable[RetrievalQuery],
    field_weights: Mapping[str, float],
    required_facets: Mapping[str, Sequence[str]] | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    filters = facet_filters(required_facets)
    docs = [doc for doc in documents if matches_facets(doc.facets, filters)] if filters else list(documents)
    query_list = [query for query in queries if query.text and query.text.strip() and query.weight > 0]
    if not query_list:
        selected = docs[: max(1, int(limit or 20))]
        return {
            "hits": [
                RetrievalHit(doc_id=doc.doc_id, payload=doc.payload, score=0.0, streams=())
                for doc in selected
            ],
            "diagnostics": {
                "model": "catalog_slice",
                "stream_count": 0,
                "candidate_count": len(docs),
                "matched_count": len(docs),
                "fts5": None,
            },
        }

    def page_payloads(ids: Set[str]) -> Mapping[str, JsonObject]:
        if not ids:
            return {}
        return {doc.doc_id: doc.payload for doc in docs if doc.doc_id in ids}

    corpus = RetrievalCorpus(
        size=len(docs),
        fields=lambda: ((doc.doc_id, doc.fields) for doc in docs),
        doc_id_at=lambda index: docs[index].doc_id,
        payloads=page_payloads,
    )
    return rank_corpus(corpus, query_list, field_weights, limit=limit)


def rank_corpus(
    corpus: RetrievalCorpus,
    query_list: list[RetrievalQuery],
    field_weights: Mapping[str, float],
    *,
    limit: int,
    verify_miss: bool = False,
) -> dict[str, Any]:
    whole = whole_word_queries(query_list)
    only_whole = bool(whole) and all(query in whole for query in query_list)
    streams = None if only_whole else _fts5_streams(corpus, query_list, field_weights, verify_miss=verify_miss)
    available = streams is not None
    if streams is None:
        standard = {query: terms for query in query_list if (terms := tokenize(query.text))}
        streams = _rank_terms(corpus.fields(), standard, field_weights, tokenize, corpus_size=corpus.size) if standard else []
    if whole or not available:
        streams = merge_word_streams(query_list, streams, corpus.fields(), whole, field_weights, corpus_size=corpus.size)
    page = rank_streams(streams, limit=max(1, int(limit or 20)), payloads=corpus.payloads)
    return page.result({
        "model": "hybrid_bm25_rrf_v1",
        "stream_count": len(streams),
        "candidate_count": corpus.size,
        "matched_count": page.matched_count,
        "fts5": available,
    })


def facet_filters(required: Mapping[str, Sequence[str]] | None) -> dict[str, set[str]]:
    filters = {}
    for key, values in (required or {}).items():
        normalized = set(map(_normalize_facet, values)) - {""}
        if normalized:
            filters[key] = normalized
    return filters


def matches_facets(facets: Mapping[str, Sequence[str]] | None, filters: Mapping[str, set[str]]) -> bool:
    for key, required in filters.items():
        if required.isdisjoint(map(_normalize_facet, (facets or {}).get(key, ()))):
            return False
    return True


def match_streams(
    queries: list[RetrievalQuery], fetch: Callable[[str], list[tuple[str, float]]],
) -> list[RankedStream]:
    rankings: dict[str, list[tuple[str, float]]] = {}
    streams = []
    for query in queries:
        expression = fts_query(query.text)
        if not expression:
            continue
        if expression not in rankings:
            rankings[expression] = fetch(expression)
        if rows := rankings[expression]:
            streams.append(RankedStream(query, rows))
    return streams


def _can_skip_fts5_inserts(documents: DocumentFields, queries: list[RetrievalQuery]) -> bool:
    # On ASCII text unicode61 only folds case. Every match needs at least
    # the start of an original word or its stem, including prefix queries.
    prefixes = set()
    for query in queries:
        if not query.text.isascii():
            return False
        for word, stem in _word_stems(query.text):
            prefixes.update((word[:4], stem[:4]))
            if len(prefixes) > 8:  # Repeated scans cost more than indexing long queries.
                return False
    for _, fields in documents:
        if not isinstance(fields, dict):
            return False
        for value in fields.values():
            if not isinstance(value, str) or not value.isascii():
                return False
            text = value.lower()
            for prefix in prefixes:
                if prefix in text:
                    return False
    return True


def _fts5_streams(
    corpus: RetrievalCorpus,
    queries: list[RetrievalQuery],
    field_weights: Mapping[str, float],
    *,
    verify_miss: bool,
) -> list[RankedStream] | None:
    if not corpus.size:
        return []
    fields = field_order((values for _, values in corpus.fields()), field_weights)
    if not fields:
        return None

    columns = ", ".join(_quote_identifier(field) for field in fields)
    try:
        with connect_sqlite(":memory:", row_factory=False) as connection:
            connection.execute(
                f"CREATE VIRTUAL TABLE docs USING fts5({columns}, content='', tokenize='unicode61 remove_diacritics 2')"
            )
            # Still prepare the INSERT and run MATCH so SQLite errors take the same fallback.
            skip = verify_miss and _can_skip_fts5_inserts(corpus.fields(), queries)
            records = () if skip else corpus.fields()
            placeholders = ", ".join("?" for _ in fields)
            connection.executemany(
                f"INSERT INTO docs(rowid, {columns}) VALUES (?, {placeholders})",
                (
                    [rowid, *[str(values.get(field) or "") for field in fields]]
                    for rowid, (_, values) in enumerate(records, start=1)
                ),
            )
            rank_args = ", ".join(str(float(field_weights.get(field, 1.0))) for field in fields)

            def fetch(expression: str) -> list[tuple[str, float]]:
                rows = connection.execute(
                    f"SELECT rowid, bm25(docs, {rank_args}) AS rank FROM docs WHERE docs MATCH ? ORDER BY rank, rowid",
                    (expression,),
                )
                return [(corpus.doc_id_at(rowid - 1), -raw_score) for rowid, raw_score in rows]

            return match_streams(queries, fetch)
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            raise
        return None


def whole_word_queries(queries: list[RetrievalQuery]) -> dict[RetrievalQuery, list[str]]:
    # unicode61 can split a word at a combining mark even inside a quoted phrase.
    return {
        query: terms for query in queries
        if not query.text.isascii() and not tokenize(query.text) and (terms := _non_latin_words(query.text))
    }


def merge_word_streams(
    queries: list[RetrievalQuery], streams: list[RankedStream], documents: DocumentFields,
    whole: Mapping[RetrievalQuery, list[str]],
    field_weights: Mapping[str, float],
    *, corpus_size: int,
) -> list[RankedStream]:
    # Reassemble in request order, including repeated queries, before reciprocal rank fusion.
    ranked = {stream.query: stream for stream in streams}
    if whole:
        for stream in _rank_terms(documents, whole, field_weights, _non_latin_words, corpus_size=corpus_size):
            ranked[stream.query] = stream
    return [ranked[query] for query in queries if query in ranked]


def _rank_terms(
    documents: DocumentFields,
    queries: Mapping[RetrievalQuery, list[str]],
    field_weights: Mapping[str, float],
    words: Callable[[object], list[str]],
    *, corpus_size: int,
) -> list[RankedStream]:
    # Reuse short labels within this batch without retaining large bodies of text.
    cached_words = lru_cache(maxsize=128)(words)
    indexed: dict[str, dict[str, float]] = {}
    doc_lengths: dict[str, float] = {}
    doc_ids = []
    doc_freq = {term: 0 for terms in queries.values() for term in terms}
    for doc_id, fields in documents:
        doc_ids.append(doc_id)
        weighted_terms: dict[str, float] = {}
        for field, value in fields.items():
            weight = float(field_weights.get(field, 1.0))
            if weight <= 0:
                continue
            tokens = cached_words(value) if type(value) is str and len(value) <= 256 else words(value)
            for term in tokens:
                weighted_terms[term] = weighted_terms.get(term, 0.0) + weight
        # Length normalization includes every term, even those no query uses.
        doc_lengths[doc_id] = sum(weighted_terms.values())
        relevant = {}
        for term in weighted_terms.keys() & doc_freq.keys():
            relevant[term] = weighted_terms[term]
            doc_freq[term] += 1
        if relevant:
            indexed[doc_id] = relevant
        else:
            indexed.pop(doc_id, None)

    total_docs = max(1, corpus_size)
    avg_len = max(sum(doc_lengths.values()) / total_docs, 1e-9)
    idfs = {
        term: math.log((total_docs - df + 0.5) / (df + 0.5) + 1.0)
        for term, df in doc_freq.items() if df
    }
    streams: list[RankedStream] = []
    for query, terms in queries.items():
        query_terms = {term: idfs[term] for term in terms if term in idfs}
        if not query_terms:
            continue
        ranked: list[tuple[str, float]] = []
        for doc_id in doc_ids:
            doc_terms = indexed.get(doc_id)
            if not doc_terms:
                continue
            score = 0.0
            doc_len = doc_lengths[doc_id]
            for term, idf in query_terms.items():
                tf = doc_terms.get(term, 0.0)
                if not tf:
                    continue
                score += idf * ((tf * 2.2) / (tf + 1.2 * (1 - 0.75 + 0.75 * (doc_len / avg_len))))
            if score > 0:
                ranked.append((doc_id, score))
        ranked.sort(key=lambda item: (-item[1], item[0]))
        if ranked:
            streams.append(RankedStream(query, ranked))
    return streams


def fuse_streams(documents: list[RetrievalDocument], streams: list[JsonObject], *, limit: int) -> list[RetrievalHit]:
    """Fuse explicitly ranked records, preserving gaps when only a subset is in scope."""
    by_id = {doc.doc_id: doc.payload for doc in documents}
    selected = []
    for stream in streams:
        query = RetrievalQuery("", str(stream.get("stream") or "retrieval"), float(stream.get("weight") or 1.0))
        rows, ranks = [], []
        for item in stream.get("ranked") or []:
            doc_id = str(item.get("doc_id") or "")
            if doc_id in by_id:
                rows.append((doc_id, item.get("raw_score")))
                ranks.append(int(item.get("rank") or 10**9))
        selected.append(RankedStream(query, rows, ranks))
    return rank_streams(selected, limit=limit, payloads=lambda ids: by_id).hits


def rank_streams(
    streams: Sequence[RankedStream],
    *,
    limit: int,
    payloads: PagePayloads,
) -> RankedPage:
    constant = RANK_CONSTANT.value()
    scores: dict[str, float] = {}
    for stream in streams:
        weight = float(stream.query.weight)
        for rank, (doc_id, _) in stream.ranked_rows():
            contribution = weight * (1.0 / (constant + rank))
            scores[doc_id] = scores.get(doc_id, 0.0) + contribution

    def order(doc_id: str) -> tuple[float, str]:
        return -scores[doc_id], doc_id

    if limit < 0 or any(not math.isfinite(stream.query.weight) for stream in streams):
        ranked_ids = sorted(scores, key=order)[:limit]
    else:
        ranked_ids = heapq.nsmallest(limit, scores, key=order)
    samples = {}
    details: dict[str, list[JsonObject]] = {doc_id: [] for doc_id in ranked_ids}
    for stream in streams:
        name = str(stream.query.stream or "retrieval")
        if stream.query.sample_size:
            ids = dict.fromkeys(doc_id for doc_id, _ in stream.rows)
            samples[name] = heapq.nsmallest(stream.query.sample_size, ids, key=order)
        weight = float(stream.query.weight)
        for rank, (doc_id, raw_score) in stream.ranked_rows():
            if doc_id in details:
                details[doc_id].append({
                    "stream": name,
                    "rank": rank,
                    "raw_score": raw_score,
                    "rrf_contribution": weight * (1.0 / (constant + rank)),
                })

    by_id = payloads(details.keys())
    hits = [
        RetrievalHit(doc_id, by_id[doc_id], scores[doc_id], tuple(sorted(details[doc_id], key=lambda item: item["stream"])))
        for doc_id in ranked_ids
    ]
    return RankedPage(hits, len(scores) - ("" in scores), samples)


def field_order(fields: Iterable[Mapping[str, str]], field_weights: Mapping[str, float]) -> list[str]:
    ordered = list(field_weights)
    for mapping in fields:
        for field in mapping:
            if field not in ordered:
                ordered.append(field)
    return ordered


def fts_query(text: str) -> str:
    parts: list[str] = []
    for word, stem in _word_stems(text):
        prefix = len(stem) >= 4
        parts.append(f"{stem}*" if prefix else stem)
        if word != stem and not (prefix and word.startswith(stem)):
            parts.append(word)
    return " OR ".join(dict.fromkeys(parts))


def _stem(token: str) -> str:
    token = token.casefold()
    if token.endswith("ies") and len(token) > 4:
        return f"{token[:-3]}y"
    if token.endswith("ing") and len(token) > 5:
        return token[:-3]
    if token.endswith("ed") and len(token) > 4:
        return token[:-2]
    if token.endswith("ness") and len(token) > 6:
        return token[:-4]
    if token.endswith("s") and not token.endswith("ss") and len(token) > 3:
        return token[:-1]
    return token


def _normalize_facet(value: object) -> str:
    return str(value or "").strip().upper().replace(":", "_")


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'
