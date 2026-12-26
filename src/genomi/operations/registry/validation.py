"""Validate public calls against the canonical catalog before starting a worker."""

from __future__ import annotations

from functools import lru_cache

from .catalog_meta import DIRECT_CAPABILITIES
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
        for key in ("type", "enum", "default", "minimum", "maximum", "pattern")
        if key in prop
    }
    if isinstance(prop.get("items"), dict):
        expected["items"] = {
            k: prop["items"][k]
            for k in ("type", "required", "enum")
            if k in prop["items"]
        }
    return expected


def _missing(value: object) -> bool:
    return (
        value is None or value == [] or (isinstance(value, str) and not value.strip())
    )


def _repair_actions(
    operation: Operation,
    params: JsonObject,
    missing: list[str],
    issues: list[JsonObject],
) -> list[JsonObject]:
    if operation.name == "genomi.list_resources" and len(issues) == 1:
        from .discovery import selector_corrections

        issue = issues[0]
        if issue["constraint"] == "enum" and issue["path"] in (
            ["tools", "capability"], ["tools", "namespace"]
        ):
            value = params["tools"][issue["path"][1]]
            if isinstance(value, str) and (actions := selector_corrections(value)):
                return actions
    actions = []
    if missing:
        if "source" in missing and "genome_source_file" in operation.requires:
            actions.append({"action": "ask_user_for_genome_source_path"})
        else:
            actions.append({"action": "fix_inputs", "missing_inputs": sorted(missing)})
    for issue in issues:
        # A root requirement group describes alternatives, never a union of
        # mandatory inputs. A supplied part of a group need not be supplied again.
        alternatives = issue.get("alternatives")
        if not issue["path"] and alternatives and all(alternatives):
            groups = [
                [key for key in group if _missing(params.get(key))]
                for group in alternatives
            ]
            if all(groups):
                actions.append(
                    {
                        "action": "complete_one_input_group",
                        "alternatives": groups,
                    }
                )
    if not actions:
        actions.append(
            {
                "action": "correct_validation_errors"
                if issues
                else "correct_unknown_parameter_names"
            }
        )
    return actions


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
    missing = [key for key in schema.get("required", []) if _missing(params.get(key))]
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
            "pattern",
        }:
            issue["expected"] = error.validator_value
        issues.append(issue)
        if len(issues) >= 12:
            break
    # JSON Schema counts an empty field as present. Require a usable value
    # in at least one whole group, just as for unconditional required inputs.
    for keyword in ("anyOf", "oneOf"):
        groups = [option.get("required", []) for option in schema.get(keyword, [])]
        if groups and all(
            any(_missing(params.get(key)) for key in group) for group in groups
        ):
            if not any(
                not issue["path"] and issue["constraint"] == keyword for issue in issues
            ):
                issues.append(
                    {"path": [], "constraint": keyword, "alternatives": groups}
                )
    if not (unknown or missing or issues):
        return
    actions = _repair_actions(operation, params, missing, issues)
    fields = {
        field
        for action in actions
        for group in action.get("alternatives", [])
        for field in group
    }
    accepted = {
        key: _expected(prop)
        for key, prop in properties.items()
        if unknown or missing or key in fields
    }
    raise OperationError(
        "invalid_params",
        f"{name} params do not fit its input schema.",
        details={
            **(details or {}),
            "skill": operation.skill,
            "unknown_params": unknown,
            "missing_required_params": missing,
            **({"validation_errors": issues} if issues else {}),
            **({"accepted_params": accepted} if unknown or missing or fields else {}),
            "next_actions": actions,
        },
    )


def validate_invocation(params: JsonObject) -> tuple[Operation, JsonObject]:
    from .table import get_operation

    require_params_in_input_schema("genomi.invoke", params)
    name = params["tool"]
    target = get_operation(name)
    if _operation_capability(target) in DIRECT_CAPABILITIES:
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
