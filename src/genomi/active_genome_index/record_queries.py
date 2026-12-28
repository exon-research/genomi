"""Unfiltered, complete observations for callers applying their own evidence policy."""

from __future__ import annotations

from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .agi_phase import PhaseSources
from .coordinate_build import ContigBounds
from .interval_mask import IntervalMask, read_mask
from .observations import called_indices, is_non_ref_placeholder
from .record_kinds import RECORD_KIND_NO_CALL, RECORD_KIND_REFERENCE_BLOCK
from .vcf import alt_is_reference_only, parse_region

if TYPE_CHECKING:
    from .reader import ActiveGenomeIndexReader

JsonObject = dict[str, Any]
MAX_RECORDS = 5000


def _span(row: JsonObject) -> tuple[str, int, int]:
    return row["chrom"], row["pos"], row["end"]


def _observation(
    row: JsonObject, mask: IntervalMask | None, bounds: ContigBounds, *, sources: PhaseSources
) -> JsonObject:
    if row["end"] < row["pos"]:
        raise ValueError("Inverted indexed record span. Check the VCF and reimport the sample.")
    # Counts address the unmodified REF, ALT1, ... vector, including uncalled
    # slots. Never turn a partial call or placeholder into zero observed copies.
    # Keep the raw row for auditing. Its represented span and any literal REF
    # padding must both fit before we can count observed alleles.
    exclusion = bounds.span_exclusion(row["chrom"], row["pos"], row["end"], row["ref"])
    indices = [] if exclusion else called_indices(row["genotype"] or "", row["alts"])
    copies = None
    if indices and row["record_kind"] != RECORD_KIND_NO_CALL:
        copies = [0] * (len(row["alts"]) + 1)
        for i in indices:
            copies[i] += 1
    result = {k: row[k] for k in (
        "chrom", "pos", "end", "id", "ref", "alts", "qual", "filter", "record_kind", "genotype",
        "sample", "info_raw", "format",
    )}
    if "offset" in row:
        result["record_offset"] = row["offset"]
    offset = row.get("offset", 0)
    member, text_ps = sources.at(offset)
    if offset < 0 and member is not None and "|" in (row["genotype"] or ""):
        result["phase_member"] = member
    if text_ps is not False and "PS" in row["format"]:
        result["phase_set_type"] = "String" if text_ps else "unsupported"
    result["allele_counts"] = copies
    if exclusion:
        result["reason"] = exclusion
    # An index can compact adjacent reference blocks with identical metrics.
    # INFO/END alone cannot establish reference coverage at a mixed ALT site.
    if row["record_kind"] == RECORD_KIND_REFERENCE_BLOCK:
        if alt_is_reference_only(row["alt"] or ""):
            result["span_basis"] = "indexed_reference_run" if "offset" in row else "vcf_reference_block"
        elif any(map(is_non_ref_placeholder, row["alts"])) and row["sample"].get("LEN") not in (None, "", "."):
            result["span_basis"] = "vcf_reference_block"
        else:
            result["span_basis"] = "literal_ref_allele" if row["end"] > row["pos"] else "reference_anchor_only"
    if mask:
        result.update(mask.coverage(*_span(row)))
    return result


def record_group(
    coords: tuple[str, int, int], rows: list[JsonObject], mask: IntervalMask | None,
    *, reason: str | None, bounds: ContigBounds, sources: PhaseSources,
) -> JsonObject:
    chrom, start, end = coords
    entry = {
        "chrom": chrom, "start": start, "end": end,
        "coverage_state": "data_returned" if rows else "in_scope_empty",
        "records": [_observation(row, mask, bounds, sources=sources) for row in rows],
    }
    if reason:
        entry["reason"] = reason
    # A crossing interval can still return usable observations on its valid side.
    if rows and all(row.get("reason") for row in entry["records"]):
        entry.setdefault("reason", entry["records"][0]["reason"])
        entry["coverage_state"] = "out_of_scope_for_input"
    elif reason and not rows:
        entry["coverage_state"] = "out_of_scope_for_input"
    if mask:
        entry.update(mask.coverage(*coords))
    return entry


def query_records(
    reader: ActiveGenomeIndexReader, regions: list[str], mask_path: Path | None,
) -> JsonObject:
    intervals = [parse_region(region) for region in regions]
    if any(end > 2**31 - 1 for _, _, end in intervals):
        raise ValueError("Region coordinates must fit within a signed 32-bit integer.")
    groups = reader.for_personal_evidence().query_regions(intervals, complete_within=MAX_RECORDS)
    bounds = reader.contig_bounds
    sources = reader.phase_sources
    mask = None
    if mask_path:
        spans = (_span(row) for rows in groups for row in rows)
        mask = read_mask(mask_path, chain(intervals, spans), genome_build=bounds.genome_build)
    entries = [
        record_group(
            coords, rows, mask, reason=bounds.exclusion(coords[0], coords[2]), bounds=bounds, sources=sources,
        )
        for coords, rows in zip(intervals, groups, strict=True)
    ]
    hits = sum(map(len, groups))
    states = {r["coverage_state"] for r in entries}
    state = "in_scope_empty" if "in_scope_empty" in states else "out_of_scope_for_input"
    if "data_returned" in states:
        state = "data_returned"
    result = {
        "status": "completed",
        "coverage_state": state,
        "record_scope": "indexed_sample_observations",
        "region_count": len(entries),
        "record_overlaps": hits,
        "regions": entries,
    }
    if mask:
        result["mask"] = {"uncompressed_sha256": mask.digest, "genome_build": bounds.genome_build}
    return result
