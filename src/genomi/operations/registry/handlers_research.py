"""Source inspection, target packets and reviewed findings."""

from ...capabilities.research import intent_research
from ...evidence import research_scope_choices
from .coerce import _bool, _int, _optional_path, _path, _require_context_value, _str, _target_kwargs, _with_context
from .errors import JsonObject, OperationError
from .validation import require_params_in_input_schema


def _inspect_publications(params: JsonObject) -> JsonObject:
    from ...capabilities.research.publications import inspect_publications

    require_params_in_input_schema("research.inspect_publications", params)
    return inspect_publications(
        _path(params, "export"),
        pmids=params.get("pmids"),
        include_abstracts=_bool(params, "include_abstracts", False),
        offset=_int(params, "offset", 0),
        limit=_int(params, "limit", 5),
    )


def _evidence_packet(params: JsonObject) -> JsonObject:
    resolved = _with_context(params, db=True, genome_build=True)
    return intent_research.evidence_packet(
        _path(resolved, "db"),
        _str(resolved, "target_type"),
        **_target_kwargs(resolved),
        source_id=resolved.get("source_id"),
        limit=_int(resolved, "limit", 20),
    )


def _evidence_record_research(params: JsonObject) -> JsonObject:
    scope = _str(params, "scope", "shared")
    if scope not in research_scope_choices():
        raise OperationError("invalid_params", "scope must be one of: " + ", ".join(research_scope_choices()))
    resolved = _with_context(
        params,
        db=True,
        shared_db=True,
        allow_shared_db_without_vcf=scope == "shared",
    )
    if scope == "private":
        _require_context_value(
            resolved,
            "db",
            "Private reviewed research requires a selected Active Genome Index or explicit private evidence DB.",
        )
    payload = resolved.get("payload")
    if payload is not None:
        if not isinstance(payload, (dict, list)):
            raise OperationError("invalid_params", "payload must be an object or array of objects")
        return intent_research.record_reviewed_research(
            _path(resolved, "db"),
            payload,
            scope=scope,
            shared_evidence_db=_optional_path(resolved, "shared_db"),
            sync_shared=_bool(resolved, "sync_shared", True),
        )
    if resolved.get("input"):
        return intent_research.record_reviewed_research_file(
            _path(resolved, "db"),
            _path(resolved, "input"),
            scope=scope,
            shared_evidence_db=_optional_path(resolved, "shared_db"),
            sync_shared=_bool(resolved, "sync_shared", True),
        )
    raise OperationError("invalid_params", "Provide input or payload for research.record.")


def _evidence_query_research(params: JsonObject) -> JsonObject:
    resolved = _with_context(params, db=True, genome_build=True)
    return intent_research.query_reviewed_research(
        _path(resolved, "db"),
        _str(resolved, "target_type"),
        **_target_kwargs(resolved),
        scope=resolved.get("scope"),
        limit=_int(resolved, "limit", 20),
    )


def _evidence_search_research(params: JsonObject) -> JsonObject:
    resolved = _with_context(params, db=True)
    return intent_research.search_reviewed_research(
        _path(resolved, "db"),
        _str(resolved, "query"),
        target_type=resolved.get("target_type"),
        scope=resolved.get("scope"),
        limit=_int(resolved, "limit", 50),
        semantic_context=resolved.get("semantic_context"),
    )
