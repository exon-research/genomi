"""Reading a journal back: search, summary, export and inventory."""

from __future__ import annotations

import re
from collections import Counter

from ....retrieval import hybrid as retrieval_hybrid
from ....retrieval import semantic as retrieval_semantic
from ....runtime.parameters.evidence import EXPANSION_WEIGHT
from ....runtime.sealed_sqlite import sealed_key_storage
from ._constants import (
    NOTEBOOK_PRIVACY_SCOPES,
    JournalError,
    JsonObject,
)
from ._entries import (
    _all_matching_entries,
    _compact_entry,
    _entry_matches,
    _hydrate_entry,
    _journal_retrieval_document,
    _memory_type,
)
from ._links import (
    _include_private_evidence,
    _is_private_evidence_link,
    _most_used_evidence_sources,
)
from ._store import (
    _connect,
    _current_agi_snapshots,
    _init_schema,
    _notebook_entry_rows,
    _selected_scopes,
    journal_db_path,
    scope_label,
)
from ._values import (
    _json_dumps,
    _normalize_tags,
    _normalize_target,
    _now,
    _optional_text,
    _tokens,
    _validate_entry_type,
)


def search_entries(
    *,
    scope: str | None = None,
    text: str | None = None,
    target: object = None,
    tags: object = None,
    entry_type: str | None = None,
    created_by: str | None = None,
    evidence_operation: str | None = None,
    limit: int = 25,
    semantic_context: object = None,
) -> JsonObject:
    semantic = retrieval_semantic.parse_semantic_context(semantic_context)
    selected_scopes = _selected_scopes(scope)
    normalized_type = _validate_entry_type(entry_type) if entry_type else None
    requested_tags = sorted(set(_normalize_tags(tags)))
    normalized_target = _normalize_target(target) if target not in (None, "") else None
    exact = (text or "").strip().lower()
    entry_id = exact if not semantic.has_hints and re.fullmatch(r"entry_[a-f0-9]{32}", exact) else None
    filter_tokens = [] if semantic.has_hints or entry_id else _tokens(text or "")
    entries: list[JsonObject] = []
    for selected_scope in selected_scopes:
        path = journal_db_path(selected_scope)
        if not path.exists():
            continue
        with _connect(path) as connection:
            _init_schema(connection)
            current = _current_agi_snapshots(connection, selected_scope)
            for row in _notebook_entry_rows(connection, selected_scope):
                if entry_id and row["entry_id"] != entry_id:
                    continue
                entry = _hydrate_entry(
                    connection,
                    row["entry_id"],
                    include_private_evidence=_include_private_evidence(),
                    current_agi_snapshots=current,
                )
                if _entry_matches(
                    entry,
                    entry_type=normalized_type,
                    tags=requested_tags,
                    target=normalized_target,
                    tokens=filter_tokens,
                    created_by=_optional_text(created_by),
                    evidence_operation=_optional_text(evidence_operation),
                ):
                    entries.append(entry)
    entries.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    selected_limit = max(1, int(limit or 25))
    total_matches = len(entries)
    retrieval_payload: JsonObject | None = None
    semantic_usage = retrieval_semantic.term_usage_payload(
        semantic,
        streams=retrieval_semantic.retrieval_streams(
            raw_query=semantic.raw_query or text,
            host_terms=retrieval_semantic.search_terms(semantic),
            private_metadata=_include_private_evidence(),
        ),
    )
    if semantic.has_hints:
        semantic_entries = _semantic_journal_entries(
            entries,
            text=text,
            semantic=semantic,
            limit=selected_limit,
        )
        entries = semantic_entries["entries"]
        retrieval_payload = semantic_entries["retrieval"]
        total_matches = int(retrieval_payload["matched_count"])
        semantic_usage = semantic_entries["semantic_context"]
    return {
        "status": "completed",
        "query": {
            "scope": scope_label(scope),
            "text": text,
            "target": normalized_target,
            "tags": requested_tags,
            "entry_type": normalized_type,
            **({"created_by": _optional_text(created_by)} if _optional_text(created_by) else {}),
            "limit": selected_limit,
        },
        "count": min(len(entries), selected_limit),
        "total_matches": total_matches,
        "entries": entries[:selected_limit],
        **({"retrieval": retrieval_payload} if retrieval_payload is not None else {}),
        "semantic_context": semantic_usage,
    }


def summarize_notebook(
    *,
    scope: str | None = None,
    target: object = None,
    tags: object = None,
    limit: int = 8,
) -> JsonObject:
    requested_tags = sorted(set(_normalize_tags(tags)))
    requested_target = _normalize_target(target) if target not in (None, "") else None
    entries = [
        entry
        for entry in _all_matching_entries(scope)
        if _entry_matches(entry, entry_type=None, tags=requested_tags, target=requested_target, tokens=[])
    ]
    selected_limit = max(1, int(limit or 8))

    current = [entry for entry in entries if not entry.get("superseded_by")]

    def of_type(entry_type: str) -> list[JsonObject]:
        return [_compact_entry(entry) for entry in current if entry["entry_type"] == entry_type][:selected_limit]

    unresolved = [
        entry
        for entry in current
        if entry["entry_type"] == "unresolved_question" or entry.get("decision_status") in {"unresolved", "unsupported"}
    ]
    to_review = [_compact_entry(entry) for entry in current if entry.get("review_reasons")]
    by_target: dict[str, JsonObject] = {}
    for entry in entries:
        if entry.get("target"):
            listed = by_target.setdefault(
                _json_dumps(entry["target"]),
                {"target": entry["target"], "entry_count": 0, "latest_entry_at": entry["created_at"]},
            )
            listed["entry_count"] += 1
            listed["latest_entry_at"] = max(listed["latest_entry_at"], entry["created_at"])
    return {
        "status": "completed",
        "scope": scope_label(scope),
        **({"target": requested_target} if requested_target is not None else {}),
        **({"tags": requested_tags} if requested_tags else {}),
        "entry_count": len(entries),
        "superseded_entry_count": len(entries) - len(current),
        "entries_to_review_count": len(to_review),
        **(
            {"targets": sorted(by_target.values(), key=lambda item: item["latest_entry_at"], reverse=True)[:selected_limit]}
            if requested_target is None
            else {}
        ),
        "summary": {
            "patient_reports": of_type("patient_report"),
            "plans": of_type("plan"),
            "key_observations": of_type("observation"),
            "hypotheses": of_type("hypothesis"),
            "decisions": of_type("decision"),
            "contradictions": of_type("contradiction"),
            "unresolved_questions": [_compact_entry(entry) for entry in unresolved[:selected_limit]],
            "clinician_questions": of_type("clinician_question"),
            "summaries": of_type("summary"),
            "entries_to_review": to_review[:selected_limit],
            "contributors": [
                {"created_by": name, "entry_count": count}
                for name, count in sorted(Counter(str(entry["created_by"]) for entry in entries).items())
            ],
            "most_used_evidence_sources": _most_used_evidence_sources(entries, selected_limit),
        },
    }


def export_memory_artifact(*, scope: str | None = None, include_private_evidence: bool = False) -> JsonObject:
    if include_private_evidence and not _include_private_evidence():
        raise JournalError(
            "active_genome_index_approval_required",
            "Explicit Active Genome Index access approval is required before exporting private evidence links.",
        )
    entries = _all_matching_entries(scope, include_private_evidence=include_private_evidence)
    memories = []
    private_omitted = 0
    for entry in entries:
        public_links = []
        omitted_for_entry = 0
        for link in entry.get("evidence_links") or []:
            if link.get("private_evidence_omitted"):
                omitted_for_entry += 1
                continue
            if _is_private_evidence_link(link) and not include_private_evidence:
                omitted_for_entry += 1
                continue
            public_links.append(link)
        private_omitted += omitted_for_entry
        memory_type = _memory_type(entry, public_links)
        memories.append(
            {
                "memory_id": entry["entry_id"],
                "memory_type": memory_type,
                "text": entry.get("content"),
                "metadata": {
                    "scope": entry.get("scope"),
                    "entry_type": entry.get("entry_type"),
                    "title": entry.get("title"),
                    "decision_status": entry.get("decision_status"),
                    "target": entry.get("target") or {},
                    "tags": entry.get("tags") or [],
                    "evidence_links": public_links,
                    "private_evidence_omitted_count": omitted_for_entry,
                    **{
                        key: entry[key]
                        for key in ("amendments", "superseded_by", "review_reasons")
                        if entry.get(key)
                    },
                    "created_at": entry.get("created_at"),
                    "updated_at": entry.get("updated_at"),
                },
            }
        )
    return {
        "status": "completed",
        "format": "memos-compatible-json",
        "generated_at": _now(),
        "scope": scope_label(scope),
        "privacy": {
            "private_evidence_included": include_private_evidence,
            "private_evidence_omitted_count": private_omitted,
        },
        "memories": memories,
    }


def journal_inventory() -> JsonObject:
    """Journals that exist independently of any genome approval."""
    return {
        f"{scope}_journal": {
            "type": "sealed_sqlite",
            "exists": journal_db_path(scope).exists(),
            "key_storage": sealed_key_storage(journal_db_path(scope)),
            "privacy_scope": NOTEBOOK_PRIVACY_SCOPES[scope],
        }
        for scope in ("session", "project")
    }


def _semantic_journal_entries(
    entries: list[JsonObject],
    *,
    text: str | None,
    semantic: retrieval_semantic.SemanticContext,
    limit: int,
) -> JsonObject:
    documents = [_journal_retrieval_document(entry) for entry in entries]
    queries: list[retrieval_hybrid.RetrievalQuery] = []
    if text:
        queries.append(retrieval_hybrid.RetrievalQuery(text=text, stream="query", weight=1.0))
    if semantic.raw_query and semantic.raw_query != text:
        queries.append(retrieval_hybrid.RetrievalQuery(text=semantic.raw_query, stream="semantic:raw_query", weight=1.0))
    terms = retrieval_semantic.search_terms(semantic)
    for index, term in enumerate(terms, start=1):
        queries.append(retrieval_hybrid.RetrievalQuery(text=term, stream=f"semantic:host_term:{index}", weight=EXPANSION_WEIGHT.value()))
    result = retrieval_hybrid.search(
        documents=documents,
        queries=queries,
        field_weights={"title": 2.0, "content": 3.0, "target": 2.0, "tags": 1.0, "evidence": 0.5},
        limit=limit,
    )
    term_matches: list[JsonObject] = []
    term_misses: list[JsonObject] = []
    for index, term in enumerate(terms, start=1):
        stream = f"semantic:host_term:{index}"
        matched = [hit.doc_id for hit in result["hits"] if any(str(detail.get("stream") or "") == stream for detail in hit.streams)]
        if matched:
            term_matches.append(
                {
                    "text": term,
                    "status": "hit",
                    "match_type": "matched_journal_entry_fields",
                    "matched_entry_ids": matched[:5],
                }
            )
        else:
            term_misses.append({"text": term, "status": "miss"})
    return {
        "entries": [hit.payload for hit in result["hits"]],
        "retrieval": {
            **result["diagnostics"],
            "retrieval_streams": retrieval_semantic.retrieval_streams(
                raw_query=semantic.raw_query or text,
                host_terms=terms,
                private_metadata=_include_private_evidence(),
            ),
        },
        "semantic_context": retrieval_semantic.term_usage_payload(
            semantic,
            term_matches=term_matches,
            term_misses=term_misses,
            streams=retrieval_semantic.retrieval_streams(
                raw_query=semantic.raw_query or text,
                host_terms=terms,
                private_metadata=_include_private_evidence(),
            ),
        ),
    }
