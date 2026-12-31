from __future__ import annotations

from pathlib import Path

from ...runtime import context as runtime_context
from ...retrieval import hybrid as retrieval_hybrid
from ...retrieval import index as retrieval_index
from ...retrieval import semantic as retrieval_semantic
from .coerce import _bool, _int, _optional_str
from .errors import JsonObject, OperationError


def _genomi_search_indexes(params: JsonObject) -> JsonObject:
    semantic = retrieval_semantic.parse_semantic_context(params.get("semantic_context"))
    query = _optional_str(params, "query")
    if not query and not semantic.has_hints:
        raise OperationError(
            "invalid_params",
            "search_indexes requires a query string or semantic_context. Use genomi.list_resources to enumerate installed reference libraries.",
        )
    include_private = _bool(params, "include_private_metadata", False)
    source_filter = _optional_str(params, "source")
    limit = _int(params, "limit", 20)
    indexes = [(path, "public") for path in retrieval_index.public_index_paths()]

    private_search_status: JsonObject = {"status": "not_requested"}
    if include_private:
        active = runtime_context.active_agi_record()
        if active is None:
            private_search_status = {"status": "no_active_genome_index"}
        elif not runtime_context.agi_access_approved(active):
            private_search_status = {
                "status": "active_genome_index_approval_required",
                "message": "Explicit session approval is required before searching Active Genome Index metadata.",
            }
        else:
            from ...runtime.job_context import require_job_revision

            require_job_revision(active)
            indexes.append((_refresh_active_metadata_index(active), "private_active_genome_index_metadata"))
            private_search_status = {"status": "included"}

    expansions = retrieval_semantic.host_queries(semantic)
    queries = retrieval_semantic.text_queries(query, semantic.raw_query) + expansions
    matches: dict[str, list[JsonObject]] = {term.stream: [] for term in expansions}
    searched: list[JsonObject] = []
    page_size = max(1, limit or 20)
    for path, scope in indexes:
        with retrieval_index.open_index(path) as snapshot:
            item = snapshot.describe(default_scope=scope)
            if scope == "public" and source_filter and item["source"] != source_filter:
                continue
            result = snapshot.search(queries=queries, limit=page_size)
        source = {"source": item["source"], "scope": item["scope"]}
        for stream, ids in result.get("stream_samples", {}).items():
            records = matches[stream]
            remaining = retrieval_semantic.TERM_SAMPLE_SIZE - len(records)
            records.extend({**source, "doc_id": doc_id} for doc_id in ids[:remaining])
        searched.append({
            **source,
            "index_path": item["index_path"],
            "retrieval": result["diagnostics"],
            "hits": [
                {
                    "doc_id": hit.doc_id,
                    "score": hit.score,
                    "streams": list(hit.streams),
                    "metadata": hit.payload,
                }
                for hit in result["hits"]
            ],
        })

    return {
        "status": "completed",
        "query": {
            "source": source_filter,
            "query": query,
            "include_private_metadata": include_private,
            "limit": limit,
        },
        "private_metadata": private_search_status,
        "search_results": searched,
        "semantic_context": retrieval_semantic.term_usage_payload(
            semantic,
            term_matches=[
                {"text": term.text, "match_type": "matched_index_metadata", "matched_records": matches[term.stream]}
                for term in expansions if matches[term.stream]
            ],
            streams=retrieval_semantic.retrieval_streams(
                raw_query=semantic.raw_query or query,
                host_terms=[term.text for term in expansions],
                private_metadata=include_private,
            ),
        ),
    }


def _refresh_active_metadata_index(active: JsonObject) -> Path:
    evidence_dir = active.get("evidence_dir")
    if not evidence_dir:
        raise OperationError("missing_context", "Active Genome Index metadata is missing evidence_dir.")
    source = "active_genome_index_metadata"
    fields = {
        "identity": " ".join(str(active.get(key) or "") for key in ("agi_id", "sample_slug", "agi_source_format", "agi_source_kind")),
        "metadata": " ".join(
            str(active.get(key) or "")
            for key in (
                "status",
                "genome_build",
                "project_dir",
                "work_dir",
                "evidence_dir",
                "reference_dir",
            )
        ),
        "outputs": " ".join(str(key) for key in (active.get("outputs") or {}).keys()),
    }
    doc = retrieval_hybrid.RetrievalDocument(
        doc_id=str(active.get("agi_id") or "active_genome_index"),
        fields=fields,
        payload={
            key: active.get(key)
            for key in (
                "agi_id",
                "sample_slug",
                "status",
                "agi_source_format",
                "agi_source_kind",
                "genome_build",
                "project_dir",
                "work_dir",
                "evidence_dir",
                "reference_dir",
                "outputs",
                "created_at",
                "updated_at",
            )
            if active.get(key) is not None
        },
        facets={"scope": ["private_metadata"], "source": [source]},
    )
    path = retrieval_index.private_index_path(evidence_dir, source)
    retrieval_index.refresh_index(
        path,
        source=source,
        documents=[doc],
        field_weights={"identity": 4.0, "metadata": 1.5, "outputs": 1.0},
        scope="private_active_genome_index_metadata",
        provenance={
            "source_id": source,
            "active_agi_id": active.get("agi_id"),
            "privacy_boundary": "metadata_only_no_genotype_truth_claims",
        },
    )
    return path
