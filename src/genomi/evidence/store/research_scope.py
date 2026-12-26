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
