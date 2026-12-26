"""Bounded evidence tables shared by the genome review and focused ClinVar scan."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

JsonObject = dict[str, Any]
SCAN_ROWS = 72
REVIEW_ROWS = 18
PAGE_GUIDANCE = "candidate_table_truncated:report_displayed_and_total_counts"


class InvalidInventoryCursor(ValueError):
    """A continuation must describe this exact selection and evidence."""


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _shares(counts: list[int], stop: int) -> list[int]:
    """Counts in a prefix of the round-robin order without walking earlier pages."""
    sizes = [0] * len(counts)
    active = list(range(len(counts)))
    for index in sorted(active, key=counts.__getitem__):
        if counts[index] * len(active) > stop:
            break
        sizes[index] = counts[index]
        stop -= counts[index]
        active.remove(index)
    if active:
        full, extra = divmod(stop, len(active))
        for rank, index in enumerate(active):
            sizes[index] = full + (rank < extra)
    return sizes


@dataclass(frozen=True)
class InventoryPage:
    """A cursor is a consistency check, never authorization to read a genome."""

    origin: str
    cursor: str | None = None
    row_budget: int = SCAN_ROWS
    agi_id: str | None = None
    custom_db: bool = False

    @classmethod
    def for_scan(
        cls, *, session: JsonObject, agi_snapshot_id: str, agi_artifact_sha256: str | None,
        evidence_db: str, **options: Any,
    ) -> InventoryPage:
        # Check the approved source before materializing files. Only the digest
        # travels in a cursor. Local database overrides stay with the caller.
        origin = _digest([session, agi_snapshot_id, agi_artifact_sha256, evidence_db])[:16]
        page = cls(origin=origin, **options)
        if page.cursor is not None and (
            not isinstance(page.cursor, str)
            or not re.fullmatch(rf"[1-9][0-9]{{0,17}}-{origin}[a-f0-9]{{32}}", page.cursor)
        ):
            raise InvalidInventoryCursor
        return page

    def select(self, scan: JsonObject) -> JsonObject:
        """Slice the complete private group table before job serialization."""
        groups = scan["candidates_by_evidence_group"]
        counts = [group["selected"] for group in groups]
        total = sum(counts)
        selection = scan["selection"]
        params = {
            "genome_build": selection["genome_build"],
            "evidence_groups": selection["selected_evidence_groups"],
            **selection["thresholds"],
        }
        if self.agi_id:
            params["agi_id"] = self.agi_id
        source = scan.pop("_inventory_source")

        def cursor_for(position: int) -> str:
            digest = _digest([position, self.origin, params, source, scan["rule_set_version"], counts, SCAN_ROWS])
            return f"{position}-{self.origin}{digest[:32]}"

        def action(**overrides: Any) -> JsonObject:
            call = {"operation": "clinvar.scan_candidates", "params": {**params, **overrides}}
            if self.custom_db:
                call["required_params"] = ["db"]
            return call

        offset = 0
        if self.cursor is not None:
            offset = int(self.cursor.partition("-")[0])
            if offset >= total or self.cursor != cursor_for(offset):
                raise InvalidInventoryCursor

        stop = min(offset + self.row_budget, total)
        starts = _shares(counts, offset)
        ends = _shares(counts, stop)
        for group, start, end in zip(groups, starts, ends, strict=True):
            if len(group["candidates"]) != group["selected"]:
                raise ValueError("Incomplete ClinVar group projection.")
            group["candidates"] = group["candidates"][start:end]
            group["offset"] = start
            group["emitted"] = end - start
            if len(groups) > 1 and end < group["selected"]:
                group["how_to_select"] = action(evidence_groups=[group["group"]])

        # Group memberships overlap. Count those separately from unique alleles
        # and from the locally retained, limited detailed candidate matrix.
        summary = scan["summary"]
        summary["group_rows"] = {
            "offset": offset, "emitted": stop - offset, "total": total, "remaining": total - stop,
        }
        envelope = scan["evidence_envelope"]
        envelope["observations"] = {
            "candidate_count": summary["selected_candidate_variants"],
            "emitted_group_rows": stop - offset,
        }
        if offset or stop < total:
            envelope["guidance"].append(PAGE_GUIDANCE)
        if stop < total:
            envelope["next_actions"].append({
                "action": "continue_candidate_inventory", **action(cursor=cursor_for(stop)),
            })
        # Keep the full work product in the private output. Background jobs
        # only need the bounded table and its evidence envelope for replay.
        # Direct callers of the initial scan also use its local detail sample.
        page = inventory_table(scan)
        page["evidence_envelope"] = envelope
        page["rule_set_version"] = scan["rule_set_version"]
        if "clinvar_compaction" in scan:
            page["clinvar_compaction"] = scan["clinvar_compaction"]
        if not offset:
            page["candidate_inventory"] = scan["candidate_inventory"]
            page["summary"] = summary
        return page


def inventory_table(scan: JsonObject) -> JsonObject:
    """The grouped public table and full-selection counts, without local paths."""
    review = scan["candidate_review_groups"]
    summary = scan["summary"]
    groups = scan["candidates_by_evidence_group"]
    # A direct local extraction may also be passed to the presenter. Its
    # requested detail limit is independent of the public table budget.
    counts = [len(group["candidates"]) for group in groups]
    if sum(counts) > SCAN_ROWS:
        groups = [
            {**group, "emitted": size, "candidates": group["candidates"][:size]}
            for group, size in zip(groups, _shares(counts, SCAN_ROWS), strict=True)
        ]
    return {
        "status": scan["status"],
        "coverage_state": scan["coverage_state"],
        "clinvar_release": scan.get("clinvar_release"),
        "selection": {
            key: scan["selection"][key]
            for key in (
                "genome_build", "selected_evidence_groups", "not_selected_evidence_groups",
                "default_groups_applied", "thresholds",
            )
        },
        "summary": {
            key: summary[key]
            for key in (
                "total_match_records",
                "total_match_variants",
                "match_basis_counts",
                "selected_candidate_variants",
                "available_evidence_group_counts",
                "bucket_counts",
                "group_rows",
            ) if key in summary
        },
        "candidate_review_groups": {key: review[key] for key in ("group_count", "group_counts_by_type")},
        "candidates_by_evidence_group": groups,
        "warnings": scan.get("warnings") or [],
    }
