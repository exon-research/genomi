"""Validate public calls against the canonical catalog before starting a worker."""

from __future__ import annotations

from functools import lru_cache

from .catalog_meta import BASE_CAPABILITIES_IN_DEFAULT_TOOLS_LIST
from .errors import JsonObject, OperationError
from .model import Operation, _operation_capability


@lru_cache(maxsize=256)
def _validator(name: str):
    from jsonschema import Draft202012Validator

    from .table import get_operation

    return Draft202012Validator(get_operation(name).input_schema)


def _expected(prop: JsonObject) -> JsonObject:
    expected = {
        key: prop[key]
        for key in ("type", "enum", "default", "minimum", "maximum")
        if key in prop
    }
    if isinstance(prop.get("items"), dict):
        expected["items"] = {
            k: prop["items"][k] for k in ("type", "required", "enum") if k in prop["items"]
        }
    return expected


def require_params_in_input_schema(
    name: str, params: JsonObject, *, details: JsonObject | None = None
) -> None:
    from .table import get_operation

    operation = get_operation(name)
    schema = operation.input_schema
    properties = schema["properties"]
    if not isinstance(params, dict):
        raise OperationError(
            "invalid_params", "Tool arguments must be an object.", details=details
        )
    unknown = sorted(set(params) - set(properties))
    missing = [
        key for key in schema.get("required", []) if params.get(key) in (None, "", [])
    ]
    issues = []
    for error in _validator(name).iter_errors(params):
        if not error.path and error.validator in {"required", "additionalProperties"}:
            continue
        # Do not echo patient input, record contents or paths in validation messages.
        issue = {"path": list(error.path), "constraint": error.validator}
        if error.validator in {"anyOf", "oneOf"}:
            issue["alternatives"] = [
                option.get("required", []) for option in error.validator_value
            ]
        elif error.validator in {
            "type",
            "enum",
            "minimum",
            "maximum",
            "minItems",
            "maxItems",
            "minLength",
            "maxLength",
            "required",
            "const",
        }:
            issue["expected"] = error.validator_value
        issues.append(issue)
        if len(issues) >= 12:
            break
    if not (unknown or missing or issues):
        return
    raise OperationError(
        "invalid_params",
        f"{name} params do not fit its input schema.",
        details={
            **(details or {}),
            "skill": operation.skill,
            "unknown_params": unknown,
            "missing_required_params": missing,
            **({"validation_errors": issues} if issues else {}),
            **(
                {"accepted_params": {k: _expected(v) for k, v in properties.items()}}
                if unknown or missing
                else {}
            ),
        },
    )


def validate_invocation(params: JsonObject) -> tuple[Operation, JsonObject]:
    from .table import get_operation

    require_params_in_input_schema("genomi.invoke", params)
    name = params["tool"]
    target = get_operation(name)
    if _operation_capability(target) in BASE_CAPABILITIES_IN_DEFAULT_TOOLS_LIST:
        raise OperationError(
            "tool_not_dispatchable",
            f"{name!r} is a base tool. Call it directly via MCP.",
            details={
                "dispatched_tool": name,
                "skill": target.skill,
                "next_actions": [{"action": "call_directly", "operation": name}],
            },
        )
    require_params_in_input_schema(
        name, params["params"], details={"dispatched_tool": name}
    )
    return target, params["params"]
