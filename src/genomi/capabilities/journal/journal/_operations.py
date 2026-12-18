from __future__ import annotations

import hashlib
from collections import Counter

from ....runtime.parameters.evidence import EXPANSION_WEIGHT
from ....runtime import context as runtime_context
from ....retrieval import hybrid as retrieval_hybrid
from ....retrieval import semantic as retrieval_semantic

from ._constants import (
    CLAIM_LIKE_ENTRY_TYPES,
    JournalError,
    JsonObject,
    NOTEBOOK_PRIVACY_SCOPES,
)
from ._origin import is_genomi_operation
from ._standing import (
    changes_from_superseded,
    entry_recorded_under_key,
    normalize_cited_entry_ids,
    record_citations,
    record_entry_key,
    record_genome_snapshot,
    record_supersession,
)
from ._helpers import (
    _all_matching_entries,
    _assert_entry_type_allowed,
    _assert_links_allowed,
    _compact_entry,
    _connect,
    _ensure_notebook,
    _entry_matches,
    _hydrate_entry,
    _include_private_evidence,
    _init_schema,
    _insert_link,
    _is_private_evidence_link,
    _journal_retrieval_document,
    _json_dumps,
    _locate_entry,
    _memory_type,
    _most_used_evidence_sources,
    _new_id,
    _normalize_decision_status,
    _normalize_link,
    _normalize_tags,
    _normalize_target,
    _notebook_for_entry,
    _now,
    _optional_text,
    _public_notebook,
    _required_text,
    scope_label,
    _selected_scopes,
    _approved_genome,
    _current_agi_snapshot_ids,
    _tokens,
    _validate_amendment_type,
    _validate_entry_type,
    _validate_scope,
    journal_db_path,
)


def append_entry(
    *,
    scope: str | None = None,
    entry_type: str | None = None,
    content: str | None = None,
    title: str | None = None,
    tags: object = None,
    target: object = None,
    evidence_links: list[JsonObject] | None = None,
    decision_status: str | None = None,
    created_by: str | None = None,
    entry_id: str | None = None,
    amendment_type: str | None = None,
    rationale: str | None = None,
    cited_entry_ids: object = None,
    supersedes_entry_id: str | None = None,
    deduplication_key: str | None = None,
) -> JsonObject:
    normalized_links = [_normalize_link(link) for link in (evidence_links or [])]
    cited = normalize_cited_entry_ids(cited_entry_ids)
    superseded_entry_id = _optional_text(supersedes_entry_id)
    key = _optional_text(deduplication_key)

    if entry_id not in (None, ""):
        set_at_creation = {
            "entry_type": entry_type, "title": title, "tags": tags, "target": target, "decision_status": decision_status,
            "created_by": created_by, "cited_entry_ids": cited, "supersedes_entry_id": superseded_entry_id,
            "deduplication_key": key,
        }
        supplied = sorted(name for name, value in set_at_creation.items() if value not in (None, "", [], {}))
        if supplied:
            raise JournalError(
                "invalid_params",
                f"{', '.join(supplied)} are recorded when an entry is created. "
                "Record a change as a new entry with supersedes_entry_id.",
            )
        return _append_to_existing_entry(
            entry_id=_required_text(entry_id, "entry_id"),
            scope=scope,
            evidence_links=normalized_links,
            amendment_content=content,
            amendment_type=amendment_type,
            rationale=rationale,
        )

    selected_scope = _validate_scope(scope)
    normalized_type = _validate_entry_type(entry_type)
    _assert_entry_type_allowed(selected_scope, normalized_type)
    _assert_links_allowed(selected_scope, normalized_links)
    requested_status = normalized_status = _normalize_decision_status(decision_status)
    warnings: list[str] = []
    genomi_links = [link for link in normalized_links if is_genomi_operation(link["operation"])]
    if normalized_type in CLAIM_LIKE_ENTRY_TYPES and not genomi_links and not cited and normalized_status is None:
        normalized_status = "unresolved"
        warnings.append(
            "claim_like_entry_with_only_host_supplied_links:decision_status_set_unresolved"
            if normalized_links
            else "claim_like_entry_without_evidence_links:decision_status_set_unresolved"
        )

    entry_id = _new_id("entry")
    now = _now()
    path = journal_db_path(selected_scope)
    request_sha256 = hashlib.sha256(
        _json_dumps(
            {
                "entry_type": normalized_type,
                "title": _optional_text(title),
                "content": _required_text(content, "content"),
                "decision_status": requested_status,
                "target": _normalize_target(target),
                "tags": _normalize_tags(tags),
                "created_by": _optional_text(created_by) or "host_agent",
                "evidence_links": normalized_links,
                "cited_entry_ids": sorted(cited),
                "supersedes_entry_id": superseded_entry_id,
            }
        ).encode("utf-8")
    ).hexdigest()
    with _connect(path) as connection:
        _init_schema(connection)
        # One writer at a time decides whether this key or this notebook already exists.
        connection.execute("begin immediate")
        notebook = _ensure_notebook(connection, selected_scope)
        current = _current_agi_snapshot_ids(connection, selected_scope)
        recorded = entry_recorded_under_key(connection, notebook["notebook_id"], key, request_sha256) if key else None
        if recorded is not None:
            entry = _hydrate_entry(connection, recorded, include_private_evidence=_include_private_evidence())
            return {
                "status": "completed",
                "journal_scope": selected_scope,
                "notebook": _public_notebook(notebook),
                "entry": entry,
                **(
                    {
                        "changes_from_superseded": changes_from_superseded(
                            connection, recorded, entry["supersedes_entry_id"], current_agi_snapshot_ids=current
                        )
                    }
                    if "supersedes_entry_id" in entry
                    else {}
                ),
                "warnings": [],
                "already_recorded": True,
            }
        connection.execute(
            """
            insert into journal_entries(
              entry_id, notebook_id, entry_type, title, content, decision_status,
              target_json, tags_json, created_by, created_at, updated_at, superseded_by
            )
            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, null)
            """,
            (
                entry_id,
                notebook["notebook_id"],
                normalized_type,
                _optional_text(title),
                _required_text(content, "content"),
                normalized_status,
                _json_dumps(_normalize_target(target)),
                _json_dumps(_normalize_tags(tags)),
                _optional_text(created_by) or "host_agent",
                now,
                now,
            ),
        )
        for link in normalized_links:
            _insert_link(connection, entry_id, link, now)
        record_citations(connection, entry_id, notebook["notebook_id"], cited)
        if selected_scope == "genome":
            record_genome_snapshot(connection, entry_id, str(_approved_genome()["agi_snapshot_id"]))
        changes: JsonObject | None = None
        if superseded_entry_id:
            record_supersession(connection, entry_id, notebook["notebook_id"], normalized_type, superseded_entry_id)
            changes = changes_from_superseded(
                connection, entry_id, superseded_entry_id, current_agi_snapshot_ids=current
            )
        if key:
            record_entry_key(connection, notebook["notebook_id"], key, request_sha256, entry_id)
        entry = _hydrate_entry(connection, entry_id, include_private_evidence=_include_private_evidence())

    return {
        "status": "completed",
        "journal_scope": selected_scope,
        "notebook": _public_notebook(notebook),
        "entry": entry,
        **({"changes_from_superseded": changes} if changes is not None else {}),
        "warnings": warnings,
    }


def _append_to_existing_entry(
    *,
    entry_id: str,
    scope: str | None,
    evidence_links: list[JsonObject],
    amendment_content: str | None,
    amendment_type: str | None,
    rationale: str | None = None,
) -> JsonObject:
    normalized_type = _validate_amendment_type(amendment_type)
    has_amendment = _optional_text(amendment_content) is not None
    if not has_amendment and not evidence_links:
        raise JournalError("invalid_params", "Provide content and/or evidence_links when entry_id is supplied.")
    located = _locate_entry(_required_text(entry_id, "entry_id"), scope=scope)
    if located is None:
        raise JournalError("not_found", f"Journal entry not found: {entry_id}")
    selected_scope, path = located
    _assert_links_allowed(selected_scope, evidence_links)
    now = _now()
    amendment: JsonObject | None = None
    with _connect(path) as connection:
        _init_schema(connection)
        connection.execute("begin immediate")
        if has_amendment:
            amendment_id = _new_id("amendment")
            connection.execute(
                """
                insert into journal_amendments(amendment_id, entry_id, amendment_type, content, rationale, created_at)
                values (?, ?, ?, ?, ?, ?)
                """,
                (
                    amendment_id,
                    entry_id,
                    normalized_type,
                    _required_text(amendment_content, "content"),
                    _optional_text(rationale),
                    now,
                ),
            )
            amendment = {
                "amendment_id": amendment_id,
                "entry_id": entry_id,
                "amendment_type": normalized_type,
                "content": _required_text(amendment_content, "content"),
                "rationale": _optional_text(rationale),
                "created_at": now,
            }
        for link in evidence_links:
            _insert_link(connection, entry_id, link, now)
        connection.execute("update journal_entries set updated_at = ? where entry_id = ?", (now, entry_id))
        entry = _hydrate_entry(connection, entry_id, include_private_evidence=_include_private_evidence())
        notebook = _notebook_for_entry(connection, entry_id)
    result: JsonObject = {
        "status": "completed",
        "journal_scope": selected_scope,
        "notebook": _public_notebook(notebook),
        "entry": entry,
    }
    if amendment is not None:
        result["amendment"] = amendment
    return result


def search_entries(
    *,
    scope: str | None = None,
    text: str | None = None,
    target: object = None,
    tag: str | None = None,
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
    requested_tags = _normalize_tags(tags)
    if tag:
        requested_tags.append(tag)
    requested_tags = sorted(set(requested_tags))
    normalized_target = _normalize_target(target) if target not in (None, "") else None
    tokens = _tokens(text or "")
    filter_tokens = [] if semantic.has_hints else tokens
    entries: list[JsonObject] = []
    for selected_scope in selected_scopes:
        path = journal_db_path(selected_scope)
        if not path.exists():
            continue
        with _connect(path) as connection:
            _init_schema(connection)
            current = _current_agi_snapshot_ids(connection, selected_scope)
            for row in connection.execute(
                "select entry_id from journal_entries order by created_at desc, rowid desc"
            ).fetchall():
                entry = _hydrate_entry(
                    connection,
                    row["entry_id"],
                    include_private_evidence=runtime_context.agi_access_approved(),
                    current_agi_snapshot_ids=current,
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
    retrieval_payload: JsonObject | None = None
    semantic_usage = retrieval_semantic.term_usage_payload(
        semantic,
        streams=retrieval_semantic.retrieval_streams(
            raw_query=semantic.raw_query or text,
            host_terms=retrieval_semantic.search_terms(semantic),
            private_metadata=runtime_context.agi_access_approved(),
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
        "total_matches": len(entries),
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
    if include_private_evidence and not runtime_context.agi_access_approved():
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
            "rule": "Private evidence links are omitted unless explicitly requested and approved for this session.",
        },
        "memories": memories,
    }


def journal_inventory() -> JsonObject:
    """Journals that exist independently of any genome approval."""
    return {
        f"{scope}_journal": {
            "type": "sqlite",
            "exists": journal_db_path(scope).exists(),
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
                private_metadata=runtime_context.agi_access_approved(),
            ),
        },
        "semantic_context": retrieval_semantic.term_usage_payload(
            semantic,
            term_matches=term_matches,
            term_misses=term_misses,
            streams=retrieval_semantic.retrieval_streams(
                raw_query=semantic.raw_query or text,
                host_terms=terms,
                private_metadata=runtime_context.agi_access_approved(),
            ),
        ),
    }
