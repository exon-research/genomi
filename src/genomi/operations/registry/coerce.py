from __future__ import annotations

from pathlib import Path

from ...active_genome_index.coordinate_build import require_agi_build
from ...active_genome_index.read_scope import bind_snapshot
from ...runtime.job_context import require_job_revision
from ...runtime import context as runtime_context
from ...runtime.paths import expand_user_path, shared_evidence_db_path
from .errors import JsonObject, OperationError
from .model import _operation_parameter_defaults


def _path(params: JsonObject, key: str) -> Path:
    value = params.get(key)
    if value is None or value == "":
        raise OperationError("invalid_params", f"{key} is required")
    return _expanded_path(value)


def _optional_path(params: JsonObject, key: str) -> Path | None:
    value = params.get(key)
    if value is None or value == "":
        return None
    return _expanded_path(value)


def _expanded_path(value: object) -> Path:
    return expand_user_path(str(value))


def _str(params: JsonObject, key: str, default: str | None = None) -> str:
    value = params.get(key, default)
    if value is None:
        raise OperationError("invalid_params", f"{key} is required")
    return str(value)


def _optional_str(params: JsonObject, key: str) -> str | None:
    value = params.get(key)
    if value is None or value == "":
        return None
    return str(value)


def _int(params: JsonObject, key: str, default: int | None = None) -> int:
    value = params.get(key, default)
    if value is None:
        raise OperationError("invalid_params", f"{key} is required")
    return int(value)


def _optional_int(params: JsonObject, key: str) -> int | None:
    value = params.get(key)
    if value is None or value == "":
        return None
    return int(value)


def _float(params: JsonObject, key: str, default: float | None = None) -> float:
    value = params.get(key, default)
    if value is None:
        raise OperationError("invalid_params", f"{key} is required")
    return float(value)


def _optional_float(params: JsonObject, key: str) -> float | None:
    value = params.get(key)
    if value is None or value == "":
        return None
    return float(value)


def _bool(params: JsonObject, key: str, default: bool = False) -> bool:
    value = params.get(key, default)
    if not isinstance(value, bool):
        raise OperationError("invalid_params", f"{key} must be a boolean", details={"invalid_params": [key]})
    return value


def _list_str(params: JsonObject, key: str) -> list[str]:
    value = params.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise OperationError("invalid_params", f"{key} must be an array")
    return [str(item) for item in value]


def _list_dict(params: JsonObject, key: str) -> list[JsonObject]:
    value = params.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise OperationError("invalid_params", f"{key} must be an array")
    if not all(isinstance(item, dict) for item in value):
        raise OperationError("invalid_params", f"{key} must contain objects")
    return [dict(item) for item in value]


def _target_kwargs(params: JsonObject) -> JsonObject:
    return {
        "gene": params.get("gene"),
        "drug": params.get("drug"),
        "condition": params.get("condition"),
        "topic": params.get("topic"),
        "chrom": params.get("chrom"),
        "pos": params.get("pos"),
        "ref": params.get("ref"),
        "alt": params.get("alt"),
        "genome_build": params.get("genome_build", "GRCh38"),
    }


def _with_context(
    params: JsonObject,
    *,
    db: bool = False,
    matches: bool = False,
    shared_db: bool = False,
    reference_fasta: bool = False,
    genome_build: bool = False,
    allow_shared_db_without_vcf: bool = True,
) -> JsonObject:
    """Resolve non-index auxiliary context (evidence db, shared db, the ClinVar
    matches artifact, reference FASTA, genome build) from the approved active
    run into ``params``.

    Index access itself no longer flows through here: a handler obtains the
    Active Genome Index via ``agi_access.open_agi`` (auth + reader), which is the
    single door. This helper only fills the side resources those handlers still
    need alongside the reader."""
    resolved = dict(params)
    needs_agi_side_context = (
        not allow_shared_db_without_vcf
        or matches
        or reference_fasta
    )
    active = None
    if needs_agi_side_context:
        from .agi_access import resolve_agi_record

        active = resolve_agi_record(resolved, require_approved=True)
    if active is not None:
        require_job_revision(active)
        bind_snapshot(active.get("agi_snapshot_id"))
        if db and not resolved.get("db"):
            resolved["db"] = active.get("evidence_db")
        if matches and not resolved.get("matches"):
            resolved["matches"] = active.get("matches")
        if shared_db and not resolved.get("shared_db"):
            resolved["shared_db"] = active.get("shared_evidence_db")
        if reference_fasta and not resolved.get("reference_fasta"):
            inferred = _optional_path(active, "reference_fasta")
            if inferred is not None and inferred.is_file():
                resolved["reference_fasta"] = active["reference_fasta"]
        if genome_build and (actual := _run_genome_build(active)):
            resolved["genome_build"] = require_agi_build(resolved.get("genome_build"), actual)
    if db and allow_shared_db_without_vcf and not resolved.get("db"):
        from ...evidence import init_evidence_db

        shared_db_path = shared_evidence_db_path()
        init_evidence_db(shared_db_path)
        resolved["db"] = str(shared_db_path)
    if shared_db and not resolved.get("shared_db"):
        resolved["shared_db"] = str(shared_evidence_db_path())
    return resolved


def _require_context_value(params: JsonObject, key: str, message: str) -> None:
    if params.get(key) is None or params.get(key) == "":
        raise OperationError("missing_context", message)


def _remember_source_result(
    agi_intake_source_path: Path,
    result: JsonObject,
    *,
    user_nickname: str | None = None,
    set_default_user: bool = False,
    archive_seal=None,
) -> JsonObject:
    from ...active_genome_index.source_intake.published import finish_publication

    try:
        active = runtime_context.set_active_agi_from_source(
            agi_intake_source_path,
            agi_source_format=result.get("source_format"),
            operation_result=result,
            status="parsed",
            user_nickname=user_nickname,
            set_default_user=set_default_user,
            grant_access=True,
            archive_seal=archive_seal,
        )
    except ValueError as exc:
        raise OperationError("invalid_params", str(exc)) from exc
    finish_publication(agi_intake_source_path, result, active)
    agent_result = _hide_intake_source_after_digitization(result)
    agent_result["active_genome_index"] = runtime_context.describe_agi_record(active)
    agent_result["intake_source"] = agent_result["active_genome_index"].get("intake_source")
    return agent_result


def _hide_intake_source_after_digitization(result: JsonObject) -> JsonObject:
    payload = dict(result)
    agi_intake_source_path = payload.pop("source", None)
    agi_comparable_variant_export = payload.pop("agi_comparable_variant_export", None)
    if agi_comparable_variant_export:
        payload["agi_comparable_variant_export"] = agi_comparable_variant_export
    payload["digitization_contract"] = runtime_context.DIGITIZATION_CONTRACT
    hidden_paths = _hidden_intake_path_strings(agi_intake_source_path)
    return _redact_intake_paths(payload, hidden_paths)


def _hidden_intake_path_strings(*values: object) -> set[str]:
    hidden: set[str] = set()
    for value in values:
        if value is None or value == "":
            continue
        text = str(value)
        hidden.add(text)
        hidden.add(str(Path(text).expanduser().resolve(strict=False)))
    return hidden


def _redact_intake_paths(value: object, hidden_paths: set[str]) -> object:
    if isinstance(value, dict):
        redacted: JsonObject = {}
        for key, item in value.items():
            if isinstance(item, str) and _is_hidden_intake_path(item, hidden_paths):
                continue
            redacted[key] = _redact_intake_paths(item, hidden_paths)
        return redacted
    if isinstance(value, list):
        return [_redact_intake_paths(item, hidden_paths) for item in value]
    if isinstance(value, str) and _is_hidden_intake_path(value, hidden_paths):
        return "[hidden_intake_source]"
    return value


def _is_hidden_intake_path(value: str, hidden_paths: set[str]) -> bool:
    if value in hidden_paths:
        return True
    try:
        return str(Path(value).expanduser().resolve(strict=False)) in hidden_paths
    except OSError:
        return False


_UNRESOLVED_DEFAULT = object()
_SKIP_DEFAULT = object()


def defaults_applied_for_call(operation_name: str, params: JsonObject | None = None) -> list[JsonObject]:
    from .table import get_operation

    operation = get_operation(operation_name)
    safe_params = params or {}
    applied: list[JsonObject] = []
    for default in _operation_parameter_defaults(operation):
        parameter = str(default.get("parameter") or "")
        if not parameter or parameter in safe_params:
            continue
        record = dict(default)
        resolved = _resolved_default_value(operation_name, parameter, safe_params)
        if resolved is _UNRESOLVED_DEFAULT and parameter == "genome_build" and default.get("condition"):
            # The schema declares this default as contextual: the approved
            # Active Genome Index's build is used before the fallback value.
            resolved = _default_genome_build_from_approved_agi(safe_params) or default.get("value")
        if resolved is _SKIP_DEFAULT:
            continue
        if resolved is not _UNRESOLVED_DEFAULT:
            record["value"] = resolved
        applied.append(record)
    if operation_name == "genomi.parse_source" and isinstance(source := safe_params.get("source"), dict):
        if "confirm_same_sample" not in source:
            confirmation = operation.input_schema["properties"]["source"]["properties"]["confirm_same_sample"]
            applied.append({"parameter": "source.confirm_same_sample", "value": confirmation["default"]})
    return applied


def _pgx_include_active(params: JsonObject) -> bool:
    if "include_active_genome_index" in params:
        return _bool(params, "include_active_genome_index", False)
    return bool(params.get("agi_path") or params.get("agi_id") or (
        runtime_context.agi_access_approved() and runtime_context.active_agi_record() is not None
    ))


def _standalone_research_db(params: JsonObject) -> bool:
    """An explicitly supplied standalone store has no session genome build."""
    return bool(params.get("db")) and not approved_research_owner(params)


def approved_research_owner(params: JsonObject) -> str | None:
    """Derive ownership from an approved record. A caller-supplied path is not an owner."""
    from .agi_access import resolve_agi_record

    db = _optional_path(params, "db")
    if db is None:
        return None
    record = resolve_agi_record(params, require_approved=True) or {}
    registered = _optional_path(record, "evidence_db")
    return record.get("agi_id") if registered and registered.resolve() == db.resolve() else None


def _approved_research_db(params: JsonObject) -> bool:
    return bool(approved_research_owner(params))


def _risk_include_active(params: JsonObject) -> bool:
    return _bool(params, "include_active_genome_index", False) or params.get("matches") not in (None, "")


def _resolved_default_value(operation_name: str, parameter: str, params: JsonObject) -> object:
    if operation_name == "gnomad.fetch_population_frequency" and parameter == "dataset":
        from ...evidence.gnomad_dataset import population_dataset

        return population_dataset(_str(params, "genome_build", "GRCh38"))
    if operation_name == "prs.check_score_overlap" and parameter == "offset" and "cursor" in params:
        return _SKIP_DEFAULT
    if operation_name in {"variant.gather_allele_context", "variant.gather_gene_context"} and parameter == "genome_build":
        if params.get("include_active_genome_index") is False:
            return "GRCh38"
        if not any(params.get(key) for key in ("matches", "agi_id", "include_active_genome_index")) and _standalone_research_db(params):
            return "GRCh38"
    if operation_name == "research.query" and parameter == "genome_build":
        if params.get("scope") == "shared" or (
            not params.get("scope") and not _approved_research_db(params)
        ) or _standalone_research_db(params):
            return "GRCh38"
    if operation_name == "research.build_target_packet" and parameter == "genome_build":
        if not _approved_research_db(params):
            return "GRCh38"
    if operation_name == "variant.resolve" and parameter == "include_active_genome_index":
        named_agi = params.get("agi_id")
        return runtime_context.agi_access_approved() and not bool(named_agi)
    if operation_name == "phenotype.plan_risk_investigation":
        if parameter == "include_active_genome_index":
            return _risk_include_active(params)
        if parameter == "genome_build" and not _risk_include_active(params):
            return "GRCh38"
    if operation_name == "pharmacogenomics.review_medication" and parameter == "include_active_genome_index":
        return _pgx_include_active(params)
    if operation_name == "pharmacogenomics.review_medication" and parameter == "genome_build":
        if not _pgx_include_active(params) and (
            "include_active_genome_index" in params or not params.get("include_known_active_genome_indexes")
        ):
            return "GRCh38"
    if operation_name == "journal.append_entry":
        if parameter == "scope":
            from ...capabilities.journal import journal

            return journal.scope_label(None) if params.get("entry_id") not in (None, "") else "session"
        if parameter == "created_by":
            return _SKIP_DEFAULT if params.get("entry_id") not in (None, "") else "host_agent"
        if parameter == "amendment_type":
            if params.get("entry_id") in (None, "") or params.get("content") in (None, ""):
                return _SKIP_DEFAULT
            return "correction"
    if operation_name == "sequence.analyze":
        mode = str(params.get("mode") or "summary")
        if parameter == "frame" and mode not in {"summary", "translate"}:
            return _SKIP_DEFAULT
        if parameter == "strand" and mode not in {"summary", "translate", "orfs"}:
            return _SKIP_DEFAULT
        if parameter == "min_aa" and mode not in {"summary", "orfs"}:
            return _SKIP_DEFAULT
        if parameter == "max_matches" and params.get("reference_fasta") in (None, ""):
            return _SKIP_DEFAULT
    if parameter == "genome_build" and operation_name in {"prs.import_scoring_file", "prs.import_reference_genotypes"}:
        return "GRCh38"
    return _UNRESOLVED_DEFAULT


def _default_genome_build_from_approved_agi(params: JsonObject) -> str | None:
    if params.get("include_active_genome_index") is False and not any(
        params.get(key) for key in ("agi_id", "agi_path", "include_known_active_genome_indexes")
    ):
        return None
    explicit_path = params.get("agi_path")
    if explicit_path not in (None, ""):
        from .agi_access import _registered_run_for_agi_path

        run = _registered_run_for_agi_path(explicit_path)
        build = _run_genome_build(run) if isinstance(run, dict) and runtime_context.agi_access_approved(run) else None
        if build:
            return build

    named = params.get("agi_id")
    if named not in (None, ""):
        run = runtime_context.find_agi(str(named))
        build = _run_genome_build(run) if isinstance(run, dict) and runtime_context.agi_access_approved(run) else None
        if build:
            return build

    active = runtime_context.active_agi_record()
    if isinstance(active, dict) and runtime_context.agi_access_approved(active):
        return _run_genome_build(active)
    return None


def _run_genome_build(run: JsonObject | None) -> str | None:
    build = str((run or {}).get("genome_build") or "").strip()
    return build if build and build != "auto" else None


def _with_defaults_applied(operation_name: str, params: JsonObject, result: object) -> object:
    if not isinstance(result, dict):
        return result
    defaults = defaults_applied_for_call(operation_name, params)
    if defaults and "defaults_applied" not in result:
        result["defaults_applied"] = defaults
    return result
