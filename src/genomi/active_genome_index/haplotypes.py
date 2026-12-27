"""Project observed diploid alleles onto a caller-supplied reference interval."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from ..coordinates import chromosome_key
from .observations import called_indices
from .phase_sets import Phase, diploid_links, diploid_orientations

_BASES = re.compile("[ACGTacgt]+")


@dataclass(frozen=True, slots=True)
class HaplotypeProjection:
    """Unordered sequence pairs conditional on the supplied observations.

    An empty pairs tuple always has a reason. record_index identifies the
    first blocking record when applicable. unverified_filters includes every
    record whose FILTER or declared sample FT differs from PASS, including
    missing assessments. Both use zero-based indices into the input records.
    """

    pairs: tuple[tuple[str, str], ...]
    unverified_filters: tuple[int, ...]
    reason: str | None = None
    record_index: int | None = None


class _Edit(NamedTuple):
    start: int
    stop: int
    bases: tuple[str, str]
    links: Phase | None


def _edit(row: Mapping[str, Any], start: int, reference: str) -> _Edit | str:
    left = row["pos"] - start
    ref = row["ref"]
    if not ref:
        return "incomplete_call"
    right = left + len(ref)
    if left < 0 or right > len(reference):
        return "crosses_boundary"
    # A retained hom-ref observation may cover just its anchor. Validate
    # all padding against the supplied reference without extending coverage.
    anchor = (
        row.get("span_basis") == "reference_anchor_only" and row["end"] == row["pos"]
    )
    if not anchor and row["end"] != row["pos"] + len(ref) - 1:
        return "nonliteral_span"
    if not _BASES.fullmatch(ref) or reference[left:right] != ref.upper():
        return "reference_mismatch"
    gt = row["genotype"] or ""
    alts = row["alts"]
    copies = called_indices(gt, alts)
    if not copies or row["allele_counts"] is None:
        return "incomplete_call"
    if len(copies) != 2:
        return "not_diploid"
    if anchor and any(copies):
        return "nonliteral_span"
    a, b = (alts[i - 1] if i else ref for i in copies)
    if not _BASES.fullmatch(a) or not _BASES.fullmatch(b):
        return "nonliteral_allele"
    links = diploid_links(gt, row["sample"])
    if isinstance(links, str):
        return links
    return _Edit(left, right, (a.upper(), b.upper()), links)


def _orientations(edits: list[_Edit]) -> tuple[list[int], list[int], int] | None:
    groups, offsets = diploid_orientations(edit.links for edit in edits)
    if -1 in offsets:
        return None
    # Only heterozygous components affect the sequences. One global
    # exchange of the two copies gives the same unordered pair.
    variables: dict[int, int] = {}
    flips = []
    for edit, group in zip(edits, groups, strict=True):
        if edit.bases[0] != edit.bases[1]:
            variables.setdefault(group, len(variables) - 1)
        flips.append(variables.get(group, -1))
    return offsets, flips, max(len(variables) - 1, 0)


def project_haplotypes(
    group: Mapping[str, Any],
    reference: str,
    *,
    max_configurations: int = 256,
    max_bases: int = 16_777_216,
) -> HaplotypeProjection:
    """Apply one sample's nonoverlapping literal calls to an exact A/C/G/T window.

    Pass the result of Callsets.decode(), one group from Callsets.query()
    or Callsets.join_sites(), or a region from active_genome_index.query_records.
    Supply all reference bases
    from group["start"] through group["end"] inclusive on the same assembly.
    Returns all distinct unordered pairs consistent with the observed diploid
    edits and supported phase sets. Unlinked sets can swap independently.

    This is a sequence projection, not a callability test. Unlisted bases
    come from the supplied reference. No FILTER, FT or BED selection is
    performed. Inspect unverified_filters and the original records and masks.
    Empty input never gives a reference pair. The limits apply to configurations
    before deduplication and to the total bases in both copies across them.
    A blocked projection always returns zero pairs, never a partial result.
    """
    if any(type(n) is not int or n < 1 for n in (max_configurations, max_bases)):
        raise ValueError("Supply positive integer projection limits.")
    if group.get("reason") == "missing_coordinates" and not group["records"]:
        return HaplotypeProjection((), (), "missing_coordinates")
    start, end = group["start"], group["end"]
    if (
        type(start) is not int
        or type(end) is not int
        or start < 1
        or not isinstance(reference, str)
        or end - start + 1 != len(reference)
        or not _BASES.fullmatch(reference)
    ):
        raise ValueError(
            "Supply one A/C/G/T reference base per position in the interval."
        )
    reference = reference.upper()
    records = group["records"]
    unverified = tuple(
        i
        for i, row in enumerate(records)
        if row["filter"] != "PASS"
        or ("FT" in row["format"] and row["sample"].get("FT") != "PASS")
    )
    if group.get("reason") or group["coverage_state"] == "out_of_scope_for_input":
        return HaplotypeProjection(
            (), unverified, group.get("reason") or "out_of_scope_for_input"
        )
    if not records:
        return HaplotypeProjection((), unverified, "no_records")
    if group["coverage_state"] != "data_returned":
        raise ValueError("Observations require a complete record group.")
    chrom = chromosome_key(str(group["chrom"]))
    edits = []
    order = sorted(range(len(records)), key=lambda i: records[i]["pos"])
    for i in order:
        row = records[i]
        if row["chrom"] != records[0]["chrom"] or chromosome_key(row["chrom"]) != chrom:
            return HaplotypeProjection((), unverified, "different_contigs", i)
        if row.get("reason"):
            return HaplotypeProjection((), unverified, row["reason"], i)
        edit = _edit(row, start, reference)
        if isinstance(edit, str):
            return HaplotypeProjection((), unverified, edit, i)
        if edits and edit.start < edits[-1].stop:
            return HaplotypeProjection((), unverified, "overlapping_records", i)
        edits.append(edit)
    orientation = _orientations(edits)
    if orientation is None:
        return HaplotypeProjection((), unverified, "inconsistent_phase")
    offsets, flips, exponent = orientation
    if exponent >= max_configurations.bit_length():
        return HaplotypeProjection((), unverified, "configuration_limit")
    count = 1 << exponent
    bases = 2 * len(reference) + sum(
        len(a) + len(b) - 2 * (right - left) for left, right, (a, b), _ in edits
    )
    if count * bases > max_bases:
        return HaplotypeProjection((), unverified, "base_limit")

    pairs = set()
    for mask in range(count):
        left, right = [], []
        last = 0
        for edit, offset, flip in zip(edits, offsets, flips, strict=True):
            gap = reference[last : edit.start]
            choice = offset ^ ((mask >> flip) & 1) if flip >= 0 else offset
            left.extend((gap, edit.bases[choice]))
            right.extend((gap, edit.bases[1 - choice]))
            last = edit.stop
        tail = reference[last:]
        a, b = "".join(left) + tail, "".join(right) + tail
        pairs.add((a, b) if a <= b else (b, a))
    return HaplotypeProjection(tuple(sorted(pairs)), unverified)
