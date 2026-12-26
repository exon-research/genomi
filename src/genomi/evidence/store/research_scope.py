"""Scope reviewed notes independently of genotype evidence and of database paths."""

from __future__ import annotations

from typing import Any


def research_filter(scope: str | None, owner: str | None) -> tuple[str, list[str | None]]:
    """Restrict before LIMIT, retrieval, and summary. Unowned rows belong to standalone use."""
    if scope == "shared":
        return "research_scope = 'shared'", []
    private = "(research_scope = 'private' and research_agi_id is ?)"
    if scope == "private":
        return private, [owner]
    return f"(research_scope = 'shared' or {private})", [owner]


def assign_research_owner(record: dict[str, Any], agi_id: str | None) -> None:
    """Only the trusted caller supplies the owner. Preserve shared record identities."""
    record["research_agi_id"] = agi_id if record["research_scope"] == "private" else None


def latest_findings(records: list[dict[str, Any]], *, scope_key: str = "scope") -> list[dict[str, Any]]:
    """Combine already authorized records, with the same precedence as the linked SQL view.

    Each list covers at most one private owner. Put the local store first to
    keep the local citation in a tie. Preserve distinct private and public IDs.
    """
    selected: dict[tuple[str, str], dict[str, Any]] = {}
    for record in records:
        key = (record[scope_key], record["finding_id"])
        if key not in selected or record["captured_at"] > selected[key]["captured_at"]:
            selected[key] = record
    return list(selected.values())
