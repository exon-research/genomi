"""Optional lossless tables for completed, session-checked evidence jobs."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ..operations.registry.catalog_meta import EVIDENCE_PRODUCING_OPERATIONS
from ..operations.registry.errors import OperationError

JsonObject = dict[str, Any]

# Only record collections change representation. Policy, warnings, defaults,
# assumptions, coverage and all scalar fields stay in their original shape.
_COLLECTIONS = frozenset(
    {
        "candidates",
        "site_depths",
        "marker_calls",
        "marker_evidence",
        "matched_records",
        "publications",
        "features",
        "segments",
        "rows",
        "matches",
        "variants",
    }
)
_CONTAINERS = frozenset(
    {
        "clinvar",
        "candidates_by_evidence_group",
        "sample_context",
        "read_review",
        "structural_review",
        "score_terms",
    }
)


def _tables(value: Any) -> Any:
    if isinstance(value, list):
        return [_tables(child) for child in value]
    if not isinstance(value, dict):
        return value
    result = dict(value)
    for key, items in value.items():
        if key in _CONTAINERS:
            result[key] = _tables(items)
        elif key in _COLLECTIONS and isinstance(items, list) and len(items) >= 2:
            first = items[0]
            if not isinstance(first, dict) or not first:
                continue
            # Unequal key sets cannot distinguish a missing field from null.
            if all(
                isinstance(row, dict) and row.keys() == first.keys() for row in items
            ):
                result[key] = {
                    "columns": list(first),
                    "rows": [[row[column] for column in first] for row in items],
                }
    return result


def _encoded(value: JsonObject) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


def job_evidence_view(
    job: JsonObject,
    presented: JsonObject,
    *,
    compact: bool,
    expected: str | None = None,
) -> JsonObject:
    """Bind replay to the canonical presented result, before MCP dispatch metadata.

    The caller must first wait for the job and validate its current session,
    selected genome and approval. A checksum is never authority to read a job.
    """
    if expected is not None:
        if hashlib.sha256(_encoded(presented)).hexdigest() != expected:
            raise OperationError(
                "evidence_trace_changed", "The presented evidence has changed."
            )
        return presented
    if (
        not compact
        or job.get("operation") not in EVIDENCE_PRODUCING_OPERATIONS
        or not job.get("job_id")
        or not presented.get("evidence_envelope")
        or "full_trace" in presented
    ):
        return presented
    view = _tables(presented)
    if view == presented:
        return presented
    original = _encoded(presented)
    view["full_trace"] = {
        "operation": "genomi.check_background_job",
        "params": {
            "job_id": job["job_id"],
            "trace_sha256": hashlib.sha256(original).hexdigest(),
        },
    }
    return view if len(_encoded(view)) < len(original) else presented
