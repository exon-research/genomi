"""Address a saved comparison to the reading that produced it, even after a newer one."""

from __future__ import annotations

from typing import Any

from ...runtime.libraries import manager as library_manager
from ..clinvar.carried_classifications import release_date
from .sample_support import call_thresholds

JsonObject = dict[str, Any]
RECORD_OPERATION = "evidence_updates.record_finding_snapshot"
COMPARE_OPERATION = "evidence_updates.compare_finding_snapshot"


def refresh_library(library: str) -> JsonObject:
    return {
        "action": "refresh_library",
        "library": library,
        "operation": "genomi.install",
        "params": {"libraries": library},
        "install_command": library_manager.install_command([library]),
    }


def record(agi_id: str, source: str) -> JsonObject:
    return {
        "action": "record_finding_snapshot", "operation": RECORD_OPERATION,
        "params": {"agi_id": agi_id, "source": source},
    }


def compare(
    agi_id: str, source: str, snapshot_id: str, *, limit: int | None = None, cursor: str | None = None,
) -> JsonObject:
    params: JsonObject = {"agi_id": agi_id, "source": source, "finding_snapshot_id": snapshot_id}
    if limit is not None:
        params.update(limit=limit, **call_thresholds())
    if cursor:
        params["cursor"] = cursor
    return {
        "action": "read_next_change_page" if cursor else "compare_finding_snapshot",
        "operation": COMPARE_OPERATION,
        "params": params,
    }


def same_release(snapshot: JsonObject, reading: JsonObject) -> bool:
    """Use the same release identity for deduplication and historical navigation."""
    first, second = snapshot["library_version"], reading["library_version"]
    return snapshot["library"] == reading["library"] and (release_date(first) or first) == (release_date(second) or second)


def previous_release(
    agi_id: str, source: str, reading: JsonObject, snapshots: list[JsonObject], limit: int,
) -> list[JsonObject]:
    """Suggest the most recent reading of a different library release, when available."""
    for snapshot in snapshots:
        if not same_release(snapshot, reading):
            return [compare(agi_id, source, snapshot["finding_snapshot_id"], limit=limit)]
    return []
