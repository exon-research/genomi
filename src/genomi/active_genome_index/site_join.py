"""Left-join caller-defined sites to observations. Leave quality policy to the caller."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..coordinates import trim_allele
from .interval_mask import read_mask
from .observations import is_non_ref_placeholder
from .record_kinds import RECORD_KIND_NO_CALL, RECORD_KIND_REFERENCE_BLOCK
from .record_queries import MAX_RECORDS, record_group
from .site_table import Site, SiteTable
from .vcf_alleles import validate_alleles

if TYPE_CHECKING:
    from .reader import ActiveGenomeIndexReader
    from ..runtime.row_export import RowWriter

JsonObject = dict[str, Any]
_BASES = frozenset("ACGT")


def literal_alleles(pos: int, ref: str, alts: list[str], *, trim: bool = True):
    if not ref or not set(ref) <= _BASES:
        return
    for i, alt in enumerate(alts, 1):
        alt = alt.upper()
        if not alt or alt == ref or not set(alt) <= _BASES:
            continue
        allele = (pos, ref, alt)
        yield i, allele, (trim_allele(*allele) or allele) if trim else allele


def observed_alleles(row: JsonObject, *, trim: bool = True):
    """Do not attribute a neighboring sample's ALT beyond a declared reference run."""
    pos, ref = row["pos"], (row["ref"] or "").upper()
    limited = (
        row["end"] < pos + len(ref) - 1
        and row["record_kind"] in (RECORD_KIND_REFERENCE_BLOCK, RECORD_KIND_NO_CALL)
        and row["sample"].get("LEN") not in (None, "", ".")
        and any(is_non_ref_placeholder(a) for a in row["alts"])
    )
    for index, original, key in literal_alleles(pos, ref, row["alts"], trim=trim or limited):
        if limited and key[0] + len(key[1]) - 1 > row["end"]:
            continue
        yield index, original, key if trim else original


def compatible_references(left: int, ref1: str, right: int, ref2: str) -> bool:
    """Two overlapping REF alleles must agree at every shared position."""
    lo, hi = max(left, right), min(left + len(ref1), right + len(ref2))
    return lo < hi and ref1[lo-left : hi-left] == ref2[lo-right : hi-right]


def allele_links(site: Site, row: JsonObject, *, in_scope: bool) -> list[JsonObject]:
    """One link per matching ALT pair. A link by itself says nothing about carriage."""
    if site.alleles is None:
        return []
    ref, alt = site.alleles
    left, right = site.pos, row["pos"]
    ref1, ref2 = ref.upper(), (row["ref"] or "").upper()
    if not compatible_references(left, ref1, right, ref2):
        return []
    targets = list(literal_alleles(left, ref1, alt.split(",")))
    counts = row["allele_counts"] if in_scope else None
    links = []
    for j, sample, key in observed_alleles(row):
        for i, original, trimmed in targets:
            if key == trimmed:
                links.append({
                    "site_alt_index": i,
                    "sample_alt_index": j,
                    "basis": "exact" if sample == original else "trimmed",
                    "copies": counts[j] if counts is not None else None,
                })
    return links


def join_sites(
    reader: ActiveGenomeIndexReader,
    sites: SiteTable,
    writer: RowWriter,
    *,
    mask_path: Path | None,
    overlaps_only: bool,
) -> JsonObject:
    bounds = reader.contig_bounds
    sources = reader.phase_sources
    mask = read_mask(mask_path, None, genome_build=bounds.genome_build) if mask_path else None
    total = unplaced = outside_count = overlapping = hits = 0
    usable_overlap = False
    with reader.site_lookup() as lookup:
        for total, site in enumerate(sites.rows((bounds,)), 1):
            if not site.pos:
                unplaced += 1
                if overlaps_only:
                    continue
                entry = {"coverage_state": "out_of_scope_for_input", "reason": "missing_coordinates", "records": []}
            else:
                span = (site.chrom, site.pos, site.end)
                reason = bounds.exclusion(site.chrom, site.end)
                group = lookup.overlapping(*span, limit=MAX_RECORDS + 1)
                if len(group) > MAX_RECORDS:
                    raise ValueError(f"Site {total} exceeds {MAX_RECORDS} records. Split the interval.")
                if group:
                    overlapping += 1
                    hits += len(group)
                elif overlaps_only:
                    outside_count += reason is not None
                    continue
                entry = record_group(span, group, mask, reason=reason, bounds=bounds, sources=sources)
                outside_count += entry["coverage_state"] == "out_of_scope_for_input"
                usable_overlap |= entry["coverage_state"] == "data_returned"
                if site.alleles is not None:
                    for row in entry["records"]:
                        if row["alts"]:
                            validate_alleles(row["ref"] or "", ",".join(row["alts"]))
                        row["allele_links"] = allele_links(site, row, in_scope=reason is None)
            writer.write({
                "site_number": total,
                "site": dict(zip(sites.columns.header, site.fields, strict=True)),
                **entry,
            })
    if not total or unplaced == total:
        raise ValueError("The table needs at least one site with coordinates.")
    if writer.count != (overlapping if overlaps_only else total):
        raise ValueError("The site join could not account for every selected row.")
    empty = "out_of_scope_for_input" if unplaced + outside_count == total else "in_scope_empty"
    return {
        "status": "completed",
        "coverage_state": "data_returned" if usable_overlap else empty,
        "record_scope": "indexed_sample_observations",
        "site_count": total,
        "unplaced_sites": unplaced,
        "overlapping_sites": overlapping,
        "record_overlaps": hits,
        "overlaps_only": overlaps_only,
        "sites": {
            "format": "vcf" if sites.columns.vcf else "tsv",
            "columns": sites.columns.names,
            "uncompressed_sha256": sites.digest.hexdigest(),
        },
        "joined_sites_export": writer.receipt(),
        **({"mask": {"uncompressed_sha256": mask.digest, "genome_build": bounds.genome_build}} if mask else {}),
    }
