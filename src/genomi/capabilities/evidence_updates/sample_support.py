"""Attach current call evidence only to the displayed ClinVar changes."""

from __future__ import annotations

from typing import Any

from ...runtime.parameters.observations import DEPTH, GQ
from ...active_genome_index.allele_depths import allele_depth_evidence
from ...active_genome_index.genotype_resolver import resolve_locus_genotype_from_records
from ...active_genome_index.reader import ActiveGenomeIndexReader
from .clinvar_changes import CHANGE_KINDS, NO_LONGER_MATCHED

_MAX_RECORDS = 50


def attach_current_support(reader: ActiveGenomeIndexReader, comparison: dict[str, Any]) -> None:
    # No current match for a lost record. Never attach today's metrics to a historical call.
    rows = [row for kind in CHANGE_KINDS if kind != NO_LONGER_MATCHED for row in comparison[kind]]
    comparison["current_call_thresholds"] = attach_current_support_for_rows(reader, rows)


def attach_current_support_for_rows(
    reader: ActiveGenomeIndexReader, rows: list[dict[str, Any]]
) -> dict[str, int]:
    """Attach live call support to displayed change rows and return the active thresholds."""
    thresholds = {
        "min_depth": DEPTH.value(),
        "min_genotype_quality": GQ.value(),
    }
    if not rows:
        return thresholds
    anchors = [(row["chrom"], row["pos"]) for row in rows]
    groups = reader.query_anchors(anchors, limit=_MAX_RECORDS + 1)
    masks = reader.event_masks_for_intervals([
        (row["chrom"], row["pos"], row["pos"] + len(row["ref"]) - 1) for row in rows
    ])
    for row, records, mask in zip(rows, groups, masks, strict=True):
        if len(records) > _MAX_RECORDS:
            row.update(support_status="unknown", anchor_records_truncated=True)
            continue
        support = resolve_locus_genotype_from_records(
            records, row["chrom"], row["pos"], row["ref"], row["alt"],
            min_depth=thresholds["min_depth"], min_genotype_quality=thresholds["min_genotype_quality"],
            event_mask=mask,
        )
        row["support_status"] = support["support_status"]
        observation = support["sample_observation"]
        for field in ("depth", "genotype_quality", "filter", "alt_allele_count"):
            if observation.get(field) is not None:
                row[field] = observation[field]
        if observation.get("alt_allele_count") and (
            depths := allele_depth_evidence(records, ref=row["ref"], alt=row["alt"])
        ):
            row["allele_depths"] = depths
    return thresholds
