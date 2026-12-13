"""Bounded evidence tables shared by the genome review and focused ClinVar scan."""

from __future__ import annotations

from typing import Any

JsonObject = dict[str, Any]


def inventory_table(scan: JsonObject, *, row_budget: int) -> JsonObject:
    """Reserve room for every nonempty evidence group. Reuse spare rows.

    The local inventory can contain many thousands of review groups and several
    views of the same allele. Count the whole inventory but send each displayed
    observation with its own provenance and support.
    """
    groups = scan["candidates_by_evidence_group"]
    sizes = [0] * len(groups)
    for _ in range(row_budget):
        available = [i for i, group in enumerate(groups) if sizes[i] < len(group["candidates"])]
        if not available:
            break
        sizes[min(available, key=sizes.__getitem__)] += 1

    table = []
    for group, size in zip(groups, sizes):
        rows = group["candidates"][:size]
        entry = {**group, "candidates": rows, "emitted": len(rows)}
        if size < group["selected"] and len(groups) > 1:
            entry["how_to_select"] = {
                "operation": "clinvar.scan_candidates",
                "params": {"evidence_groups": [group["group"]]},
            }
        table.append(entry)
    review = scan["candidate_review_groups"]
    summary = scan["summary"]
    return {
        "status": scan["status"],
        "coverage_state": scan["coverage_state"],
        "clinvar_release": scan.get("clinvar_release"),
        "summary": {
            key: summary[key]
            for key in (
                "total_match_records",
                "total_match_variants",
                "match_basis_counts",
                "selected_candidate_variants",
                "available_evidence_group_counts",
                "bucket_counts",
            )
        },
        "candidate_review_groups": {key: review[key] for key in ("group_count", "group_counts_by_type")},
        "candidates_by_evidence_group": table,
        "warnings": scan.get("warnings") or [],
    }
