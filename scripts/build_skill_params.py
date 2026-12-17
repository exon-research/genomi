#!/usr/bin/env python3
"""Write each tool's parameters into its section of the focused skill documents.

Capability tools are reached through ``genomi.invoke``, so a host never sees
their input schemas in ``tools/list``; the skill document is where it learns
the parameter names. The ``**Params**`` line of every ``### <tool>`` section
is generated here from the tool's own input schema.

    python scripts/build_skill_params.py          # rewrite the documents
    python scripts/build_skill_params.py --check  # exit 1 when a document is stale
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from genomi.operations.registry import TOOL_CATALOG_OPERATIONS  # noqa: E402
from genomi.operations.registry.table import get_operation  # noqa: E402

PARAMS_PREFIX = "**Params**: "
_SECTION_HEADING_RE = re.compile(r"^### ([a-z_]+\.[a-z_0-9]+)[ \t]*$", re.MULTILINE)
_NEXT_HEADING_RE = re.compile(r"^#{2,3} ", re.MULTILINE)


def skill_documents() -> list[Path]:
    return sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))


def params_line(tool: str) -> str:
    definition = get_operation(tool).tool_definition()
    schema = definition["inputSchema"]
    properties: dict[str, Any] = schema.get("properties") or {}
    required = list(schema.get("required") or [])
    from_session = set(definition["annotations"].get("contextOptional") or [])
    ordered = [*required, *(name for name in properties if name not in required)]
    if not ordered:
        return PARAMS_PREFIX + "none."
    line = (
        PARAMS_PREFIX
        + "; ".join(
            _param(name, properties.get(name) or {}, required=name in required, from_session=name in from_session)
            for name in ordered
        )
        + "."
    )
    # The tool definition states its either-or input requirements here.
    constraint = str(schema.get("description") or "").strip()
    return f"{line} {constraint}" if constraint else line


def _param(name: str, schema: dict[str, Any], *, required: bool, from_session: bool) -> str:
    if "minimum" in schema and "maximum" in schema and not (from_session or required or "enum" in schema):
        bounds = f"[{_literal(schema['minimum'])}, {_literal(schema['maximum'])}]"
        default = f" = {_literal(schema['default'])}" if "default" in schema else ""
        return f"`{name}` ({_type(schema)} {bounds}{default})"
    facts = [_type(schema)]
    if required:
        facts.append("required")
    if "enum" in schema:
        facts.append("one of " + " | ".join(str(value) for value in schema["enum"]))
    if "default" in schema:
        facts.append(f"default {_literal(schema['default'])}")
    if "minimum" in schema:
        facts.append(f"at least {_literal(schema['minimum'])}")
    if "maximum" in schema:
        facts.append(f"at most {_literal(schema['maximum'])}")
    if from_session:
        # Genomi fills these from the selected session context; a host omits them.
        facts.append("session")
    return f"`{name}` ({', '.join(facts)})"


def _type(schema: dict[str, Any]) -> str:
    if schema.get("description") == "Local filesystem path.":
        return "path"
    if any("const" in branch for branch in schema.get("oneOf", ())):
        return " or ".join(
            _literal(item["const"]) if "const" in item else _type(item)
            for item in schema["oneOf"]
        )
    if isinstance(schema.get("type"), list):
        return " or ".join(schema["type"])
    kind = str(schema.get("type") or "any")
    if kind == "array":
        items = schema.get("items") or {}
        if "enum" in items:
            return "array of " + " | ".join(str(value) for value in items["enum"])
        return f"array of {items.get('type') or 'any'}"
    return kind


def _literal(value: Any) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def with_params_lines(text: str) -> str:
    """Return ``text`` with the Params line of every tool section regenerated."""

    pieces: list[str] = []
    cursor = 0
    for heading in _SECTION_HEADING_RE.finditer(text):
        tool = heading.group(1)
        if tool not in TOOL_CATALOG_OPERATIONS:
            continue
        next_heading = _NEXT_HEADING_RE.search(text, heading.end())
        end = next_heading.start() if next_heading else len(text)
        pieces.append(text[cursor : heading.end()])
        pieces.append(_section_body(text[heading.end() : end], params_line(tool)))
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _section_body(body: str, line: str) -> str:
    paragraphs = [paragraph for paragraph in body.strip("\n").split("\n\n") if not paragraph.startswith(PARAMS_PREFIX)]
    # The first paragraph says what the tool does; its parameters come next.
    paragraphs.insert(min(1, len(paragraphs)), line)
    return "\n\n" + "\n\n".join(paragraphs) + "\n\n"


def main() -> int:
    check = "--check" in sys.argv[1:]
    stale: list[str] = []
    for path in skill_documents():
        current = path.read_text(encoding="utf-8")
        updated = with_params_lines(current)
        if updated == current:
            continue
        stale.append(str(path.relative_to(REPO_ROOT)))
        if not check:
            path.write_text(updated, encoding="utf-8")
    if check and stale:
        print("stale skill parameter lines: " + ", ".join(stale))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
