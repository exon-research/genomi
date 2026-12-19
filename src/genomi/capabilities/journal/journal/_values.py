"""Values a journal record is made of: text, tags, targets, statuses, ids and timestamps."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from ._constants import (
    AMENDMENT_TYPES,
    DECISION_STATUSES,
    ENTRY_TYPES,
    NOTEBOOK_TITLES,
    JournalError,
    JsonObject,
)


def _assert_entry_type_allowed(scope: str, entry_type: str) -> None:
    if scope == "project" and entry_type in {"patient_report", "clinician_question"}:
        raise JournalError(
            "private_evidence_not_allowed",
            "Project journals cannot store patient reports or clinician questions. Use the session or genome journal.",
        )


def _validate_scope(scope: str | None) -> str:
    selected = str(scope or "session").strip().lower()
    if selected not in NOTEBOOK_TITLES:
        raise JournalError("invalid_params", "scope must be session, project or genome.")
    return selected


def _validate_entry_type(entry_type: str | None) -> str:
    selected = str(entry_type or "").strip().lower()
    if selected not in ENTRY_TYPES:
        raise JournalError("invalid_params", f"entry_type must be one of: {', '.join(sorted(ENTRY_TYPES))}.")
    return selected


def _validate_amendment_type(amendment_type: str | None) -> str:
    selected = str(amendment_type or "correction").strip().lower()
    if selected not in AMENDMENT_TYPES:
        raise JournalError("invalid_params", f"amendment_type must be one of: {', '.join(sorted(AMENDMENT_TYPES))}.")
    return selected


def _normalize_decision_status(status: str | None) -> str | None:
    if status in (None, ""):
        return None
    selected = str(status).strip().lower()
    if selected not in DECISION_STATUSES:
        raise JournalError("invalid_params", f"decision_status must be one of: {', '.join(sorted(DECISION_STATUSES))}.")
    return selected


def _normalize_tags(tags: object) -> list[str]:
    if tags in (None, ""):
        return []
    if isinstance(tags, str):
        values = [piece.strip() for piece in tags.split(",")]
    elif isinstance(tags, list):
        values = [str(item).strip() for item in tags]
    else:
        raise JournalError("invalid_params", "tags must be an array of strings or a comma-separated string.")
    return sorted({value for value in values if value})


def _normalize_target(target: object) -> JsonObject:
    if target in (None, ""):
        return {}
    if isinstance(target, dict):
        return {str(key): value for key, value in target.items() if value not in (None, "")}
    return {"text": str(target)}


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _tokens(text: str) -> list[str]:
    return [token for token in "".join(character.lower() if character.isalnum() else " " for character in text).split() if token]


def _required_text(value: object, key: str) -> str:
    if value is None or not str(value).strip():
        raise JournalError("invalid_params", f"{key} is required.")
    return str(value)


def _optional_text(value: object) -> str | None:
    if value is None or not str(value).strip():
        return None
    return str(value)


def _json_dumps(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _json_loads(value: object, default: object) -> Any:
    if not isinstance(value, str) or not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _row_dict(row: sqlite3.Row) -> JsonObject:
    return {key: row[key] for key in row.keys()}  # noqa: SIM118 — sqlite3.Row iteration yields values, .keys() yields column names


def _drop_none(value: JsonObject) -> JsonObject:
    return {key: item for key, item in value.items() if item is not None}


def _digest(value: object) -> str:
    return hashlib.sha256(str(value).encode("utf-8", errors="replace")).hexdigest()[:16]


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def written_text(value: object) -> list[str]:
    """Every piece of text the host wrote into a value, the names of its fields included."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in (str(key), *written_text(item))]
    if isinstance(value, list | tuple):
        return [text for item in value for text in written_text(item)]
    return []


def text_values(value: object) -> list[str]:
    """The text inside a target, a tag list or any nesting of them. A number or a flag is not text."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in text_values(item)]
    if isinstance(value, list):
        return [text for item in value for text in text_values(item)]
    return []
