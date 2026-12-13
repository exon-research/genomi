"""Catalog-backed discovery and correction of public identifiers.

Literal matches support discovery and recovery. Only exact names and filters
may dispatch an operation or expand its skill documents.
"""

from __future__ import annotations

import difflib
import os

from ...runtime import skill_assets
from .catalog_meta import (
    CAPABILITY_ENTRY_OPERATIONS,
    CAPABILITY_METADATA,
    CAPABILITY_ORDER,
    DIRECT_CAPABILITIES,
    NAMESPACE_ORDER,
    TOOL_CATALOG_OPERATIONS,
    _operation_namespace,
)
from .errors import JsonObject, OperationError
from .model import Operation, _operation_capability


def _listed(capability: str) -> bool:
    if capability == "genomilab":
        return os.environ.get("GENOMI_MCP_GENOMILAB") == "1"
    return CAPABILITY_METADATA[capability]["default_complete"]


def capability_index() -> JsonObject:
    """Link selectors to the skill paths without repeating tool definitions."""
    namespaces = {capability: set() for capability in CAPABILITY_ORDER}
    for name, entry in TOOL_CATALOG_OPERATIONS.items():
        namespaces[entry["capability"]].add(_operation_namespace(name))
    return {
        capability: {
            "namespaces": sorted(namespaces[capability]),
            "skill_documents": list(metadata["skill_documents"]),
            **(
                {"default_complete": True}
                if _listed(capability)
                else {
                    "entry_operations": list(CAPABILITY_ENTRY_OPERATIONS[capability]),
                    **({"direct_only": True} if capability in DIRECT_CAPABILITIES else {}),
                }
            ),
        }
        for capability, metadata in CAPABILITY_METADATA.items()
    }


def match_operations(operations: list[Operation], query: str) -> JsonObject:
    """Filter public definitions literally. No execution, ranking or skill reads."""
    terms = set(query.casefold().split())
    matches = {}
    for op in sorted(operations, key=lambda item: item.name):
        capability = _operation_capability(op)
        description = op.description or ""
        text = f"{op.name} {capability} {description}".casefold()
        remaining = {term for term in terms if term not in text}
        parameters = (op.input_schema or {}).get("properties", {})
        fields = [
            field for field in parameters
            if any(term in field.casefold() for term in remaining)
        ]
        if remaining and not all(
            any(term in field.casefold() for field in fields) for term in remaining
        ):
            continue
        matches[op.name] = {
            "capability": capability,
            "description": description,
            **({"direct_only": True} if capability in DIRECT_CAPABILITIES else {}),
            **({"matching_parameters": fields} if fields else {}),
        }
    # Never truncate or rank the set. Broad searches act as a directory.
    if len(matches) > 12:
        for item in matches.values():
            del item["description"]
    return {"operation_matches": matches}


def _operation_guidance(content: str, name: str) -> str:
    """Keep shared guidance and the named operation's complete reference.

    Skill sources use a level-three qualified name for each reference. Only
    sibling catalog entries are elided. Non-tool sections remain verbatim.
    """
    if f"### {name}" not in content.splitlines():
        return content
    lines = []
    include = True
    for line in content.splitlines(keepends=True):
        if line.startswith(("# ", "## ", "### ")):
            heading = line.removeprefix("### ").strip()
            include = heading == name or heading not in TOOL_CATALOG_OPERATIONS
        if include:
            lines.append(line)
    return "".join(lines)


def focused_skill_context(
    operations: list[Operation], *, exact: bool = False
) -> JsonObject:
    """Return focused guidance beside an explicitly expanded tool category."""

    capability_ids = sorted(
        {_operation_capability(operation) for operation in operations}
    )
    documents: list[JsonObject] = []
    seen_paths: set[str] = set()
    for capability_id in capability_ids:
        metadata = CAPABILITY_METADATA.get(capability_id) or {}
        paths = [operations[0].skill] if exact else metadata.get("skill_documents") or []
        for relative_path in paths:
            path = str(relative_path)
            if path in seen_paths:
                continue
            seen_paths.add(path)
            candidate = skill_assets.skill_document_path(path)
            document: JsonObject = {
                "capability": capability_id,
                "path": path,
                "status": "available" if candidate is not None else "unavailable",
            }
            if candidate is not None:
                content = candidate.read_text(encoding="utf-8")
                document["content"] = _operation_guidance(content, operations[0].name) if exact else content
            documents.append(document)
    return {
        "capabilities": capability_ids,
        "default_complete": all(_listed(capability) for capability in capability_ids),
        "documents": documents,
    }


def _identifier_matches(identifier: str) -> list[str]:
    if identifier in TOOL_CATALOG_OPERATIONS:
        return [identifier]
    if identifier in NAMESPACE_ORDER:
        return sorted(
            name
            for name in TOOL_CATALOG_OPERATIONS
            if _operation_namespace(name) == identifier
        )
    if identifier in CAPABILITY_METADATA:
        return sorted(
            name
            for name, entry in TOOL_CATALOG_OPERATIONS.items()
            if entry["capability"] == identifier
        )
    paths = {identifier, f"skills/{identifier}/SKILL.md"}
    return sorted(
        name
        for name, entry in TOOL_CATALOG_OPERATIONS.items()
        if entry.get("skill") in paths
    )


def unknown_library_error(
    requested: list[str], unknown: list[str], known: list[str]
) -> OperationError:
    """Offer read-only checks for declared dependencies, never guessed installs."""
    candidates = set()
    resolved = True
    for identifier in unknown:
        dependencies = {
            library
            for name in _identifier_matches(identifier)
            for library in TOOL_CATALOG_OPERATIONS[name].get("optional_libraries", [])
            if library in known
        }
        if not dependencies:
            resolved = False
        candidates.update(
            dependencies
            or difflib.get_close_matches(identifier, known, n=5, cutoff=0.4)
        )
    action: JsonObject = {"action": "choose_from_known_libraries"}
    if resolved:
        action = {
            "action": "check_declared_libraries",
            "operation": "genomi.check_libraries",
            "params": {
                "libraries": sorted(candidates.union(set(requested) - set(unknown)))
            },
        }
    return OperationError(
        "unknown_library",
        f"Unknown Genomi library: {', '.join(unknown)}",
        details={
            "requested_libraries": unknown,
            "closest_libraries": sorted(candidates),
            "known_libraries": known,
            "next_actions": [action],
        },
    )


def _discovery_actions(names: list[str]) -> list[JsonObject]:
    capabilities = sorted(
        {TOOL_CATALOG_OPERATIONS[name]["capability"] for name in names}
    )
    return [
        {
            "action": "inspect_tool_definitions",
            "method": "tools/list",
            "params": {"capability": capability},
        }
        for capability in capabilities
    ]


def select_operations(
    operations: list[Operation], capability: str | None, namespace: str | None
) -> list[Operation]:
    if capability in (None, "") and namespace in (None, ""):
        return [
            operation
            for operation in operations
            if _listed(_operation_capability(operation))
        ]
    for key, value, choices in (
        ("capability", capability, CAPABILITY_ORDER),
        ("namespace", namespace, NAMESPACE_ORDER),
    ):
        if value not in (None, "") and value not in choices:
            matches = _identifier_matches(value) if isinstance(value, str) else []
            raise OperationError(
                "invalid_params",
                f"{key} must be one of: {', '.join(choices)}",
                details={"next_actions": _discovery_actions(matches)}
                if matches
                else {"capability_index": capability_index()},
            )
    selected = [
        operation
        for operation in operations
        if (not capability or _operation_capability(operation) == capability)
        and (not namespace or _operation_namespace(operation.name) == namespace)
    ]
    if not selected:
        matches = _identifier_matches(capability or "") + _identifier_matches(
            namespace or ""
        )
        raise OperationError(
            "invalid_params",
            "No operations match the selected capability and namespace.",
            details={"next_actions": _discovery_actions(matches)},
        )
    return selected


def unknown_operation_error(name: str) -> OperationError:
    prefix, _, verb = name.partition(".")
    matches = _identifier_matches(name) or _identifier_matches(prefix)
    details: JsonObject = {"requested_operation": name}
    if matches:
        matches = [op for op in matches if op.partition(".")[2] == verb] or matches
        details["available_operations"] = matches
        details["skill_documents"] = sorted(
            {TOOL_CATALOG_OPERATIONS[op]["skill"] for op in matches}
        )
        details["next_actions"] = _discovery_actions(matches)
    else:
        details["closest_operations"] = difflib.get_close_matches(
            name, list(TOOL_CATALOG_OPERATIONS), n=5, cutoff=0.5
        )
        details["operation_namespaces"] = list(NAMESPACE_ORDER)
    return OperationError(
        "unknown_operation", f"Unknown operation: {name}", details=details
    )
