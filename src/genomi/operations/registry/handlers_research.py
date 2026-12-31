"""Source inspection, target packets and reviewed findings."""

from ...capabilities.research import intent_research
from ...evidence import research_scope_choices
from ...runtime import context as runtime_context
from ...runtime.paths import shared_evidence_db_path
from .agi_access import _approval_error, require_session_access, resolve_agi_record
from .coerce import (
    approved_research_owner, _approved_research_db, _bool, _int, _optional_path, _path, _require_context_value,
    _standalone_research_db, _str, _target_kwargs, _with_context,
)
from .errors import JsonObject, OperationError
from .validation import require_params_in_input_schema


def _research_list_sources(params: JsonObject) -> JsonObject:
    return intent_research.source_catalog(target_type=params.get("target_type"), source_id=params.get("source_id"))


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


def _fetch_source_records(params: JsonObject) -> JsonObject:
    from ...capabilities.research.source_search import OPERATION, fetch_source_records

    require_params_in_input_schema(OPERATION, params)
    return fetch_source_records(_str(params, "source"), _str(params, "query").strip(), limit=_int(params, "limit", 10))


def _evidence_packet(params: JsonObject) -> JsonObject:
    selected = _approved_research_db(params)
    resolved = _with_context(params, db=True, genome_build=True, allow_shared_db_without_vcf=not selected)
    database = _path(resolved, "db").resolve()
    record = resolve_agi_record(resolved, require_approved=True) if selected else None
    if selected and (not record or _path(record, "evidence_db").resolve() != database):
        raise _approval_error("reading the selected genome's research")
    return intent_research.evidence_packet(
        database,
        _str(resolved, "target_type"),
        **_target_kwargs(resolved),
        scope=None if selected else "shared",
        agi_id=record["agi_id"] if record else None,
        requires_db=database != shared_evidence_db_path().resolve(),
        source_id=resolved.get("source_id"),
        limit=_int(resolved, "limit", 20),
    )


def _research_context(
    params: JsonObject, *, recording: bool = False, genome_build: bool = False
) -> JsonObject:
    """Route private reads and writes through the same approved evidence store."""
    scope = _str(params, "scope", "shared")
    if scope not in research_scope_choices():
        raise OperationError("invalid_params", "scope must be one of: " + ", ".join(research_scope_choices()))
    # The reader initializes the shared store on its own connection.
    if not recording and scope == "shared" and not params.get("db"):
        return {**params, "db": str(shared_evidence_db_path()), "scope": scope}
    # An explicitly selected profile database defaults to a combined read.
    # Its coordinates follow the profile even without a scope argument.
    combined = not recording and not params.get("scope") and _approved_research_db(params)
    resolved = _with_context(
        params,
        db=True,
        shared_db=recording,
        genome_build=genome_build or recording,
        allow_shared_db_without_vcf=(scope == "shared" and not combined) or _standalone_research_db(params),
    )
    if scope == "private":
        if not resolved.get("db") and runtime_context.active_agi_record() is not None:
            require_session_access("accessing private reviewed research")
        _require_context_value(
            resolved,
            "db",
            "Private reviewed research requires a selected Active Genome Index or explicit private evidence DB.",
        )
        database = _path(resolved, "db").resolve()
        sync_target = _optional_path(resolved, "shared_db")
        if database == shared_evidence_db_path().resolve() or (sync_target and database == sync_target.resolve()):
            raise OperationError("invalid_params", "Private reviewed research requires a private evidence DB.")
    return resolved


def _evidence_record_research(params: JsonObject) -> JsonObject:
    resolved = _research_context(params, recording=True)
    scope = _str(resolved, "scope", "shared")
    payload = resolved.get("payload")
    if payload is not None:
        if not isinstance(payload, (dict, list)):
            raise OperationError("invalid_params", "payload must be an object or array of objects")
        return intent_research.record_reviewed_research(
            _path(resolved, "db"),
            payload,
            scope=scope,
            research_agi_id=approved_research_owner(resolved) if scope == "private" else None,
            agi_genome_build=resolved.get("genome_build"),
            shared_evidence_db=_optional_path(resolved, "shared_db"),
            sync_shared=_bool(resolved, "sync_shared", True),
        )
    if resolved.get("input"):
        return intent_research.record_reviewed_research_file(
            _path(resolved, "db"),
            _path(resolved, "input"),
            scope=scope,
            research_agi_id=approved_research_owner(resolved) if scope == "private" else None,
            agi_genome_build=resolved.get("genome_build"),
            shared_evidence_db=_optional_path(resolved, "shared_db"),
            sync_shared=_bool(resolved, "sync_shared", True),
        )
    raise OperationError("invalid_params", "Provide input or payload for research.record.")


def _evidence_query_research(params: JsonObject) -> JsonObject:
    resolved = _research_context(params, genome_build=True)
    return intent_research.query_reviewed_research(
        _path(resolved, "db"),
        _str(resolved, "target_type"),
        **_target_kwargs(resolved),
        scope=resolved.get("scope"),
        research_agi_id=None if resolved.get("scope") == "shared" else approved_research_owner(resolved),
        limit=_int(resolved, "limit", 20),
    )


def _evidence_search_research(params: JsonObject) -> JsonObject:
    require_params_in_input_schema("research.search", params)
    resolved = _research_context(params)
    return intent_research.search_reviewed_research(
        _path(resolved, "db"),
        _str(resolved, "query"),
        target_type=resolved.get("target_type"),
        scope=resolved.get("scope"),
        research_agi_id=None if resolved.get("scope") == "shared" else approved_research_owner(resolved),
        limit=_int(resolved, "limit", 50),
        semantic_context=resolved.get("semantic_context"),
    )
