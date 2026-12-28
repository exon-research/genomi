"""Project observed diploid alleles onto a caller-supplied reference interval."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

from ..coordinates import chromosome_key
from .observations import called_indices
from .phase_sets import PRIMARY_PHASE, Phase, diploid_links, diploid_orientations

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
    record: int  # GT slot order used by these bases


def _edit(
    row: Mapping[str, Any], index: int, start: int, reference: str
) -> tuple[_Edit, Phase | None] | str:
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
    ps_type = row.get("phase_set_type", "Integer")
    if ps_type == "redacted" and "|" in gt:
        return "unsupported_phase"
    text_ps = ps_type == "String" if ps_type in ("String", "Integer") else None
    member = PRIMARY_PHASE
    if row.get("record_offset", 0) < 0:
        member = row.get("phase_member")
        if type(member) is not int or member < 0:
            member = None
    links = diploid_links(gt, row["sample"], text_ps=text_ps, member=member)
    if isinstance(links, str):
        return links
    return _Edit(left, right, (a.upper(), b.upper()), index), links


def _merge_split(
    first: _Edit,
    other: _Edit,
    records: Sequence[Mapping[str, Any]],
    declared: set[str],
    constraints: list[tuple[int, int, int]],
) -> _Edit | None:
    """Combine only disjoint literal ALT lists at one exact REF interval."""
    if first.start != other.start or first.stop != other.stop:
        return None
    # Both literal REF strings already match the same reference slice.
    ref = records[first.record]["ref"].upper()
    # A split zero excludes every ALT on its own row. Check even uncarried
    # alleles, registering each row only once across the entire locus.
    pending = (other.record,) if declared else (first.record, other.record)
    for i in pending:
        row = records[i]
        if not row["alts"] or row["end"] != row["pos"] + len(ref) - 1:
            return None
        for raw in row["alts"]:
            alt = raw.upper()
            if alt == ref or alt in declared or not _BASES.fullmatch(raw):
                return None
            declared.add(alt)

    if other.bases == (ref, ref):
        return first
    if first.bases == (ref, ref):
        return other
    if ref not in first.bases or ref not in other.bases:
        return None  # More than two non-reference copies.

    # Both rows carry one ALT. Place the second in the first row's zero
    # slot and enforce that same assignment throughout both phase sets.
    empty = first.bases.index(ref)
    carried = 1 - other.bases.index(ref)
    constraints.append((first.record, other.record, empty ^ carried))
    bases = list(first.bases)
    bases[empty] = other.bases[carried]
    return first._replace(bases=(bases[0], bases[1]))


def _orientations(
    edits: list[_Edit],
    phases: list[Phase | None],
    constraints: list[tuple[int, int, int]],
) -> tuple[list[int], list[int], int] | None:
    # Keep all phase links, even on split zero rows with no edit of their own.
    groups, offsets = diploid_orientations(phases, slot_constraints=constraints)
    if -1 in offsets:
        return None
    # Only heterozygous components affect the sequences. One global
    # exchange of the two copies gives the same unordered pair.
    variables: dict[int, int] = {}
    flips = []
    for edit in edits:
        group = groups[edit.record]
        if edit.bases[0] != edit.bases[1]:
            variables.setdefault(group, len(variables) - 1)
        flips.append(variables.get(group, -1))
    return [offsets[e.record] for e in edits], flips, max(len(variables) - 1, 0)


def project_haplotypes(
    group: Mapping[str, Any],
    reference: str,
    *,
    max_configurations: int = 256,
    max_bases: int = 16_777_216,
) -> HaplotypeProjection:
    """Apply one sample's literal diploid calls to an exact A/C/G/T window.

    Pass the result of Callsets.decode(), one group from Callsets.query()
    or Callsets.join_sites(), or a region from active_genome_index.query_records.
    Supply all reference bases
    from group["start"] through group["end"] inclusive on the same assembly.
    Returns all distinct unordered pairs consistent with the observed diploid
    edits and supported phase sets. Unlinked sets can swap independently.
    Scalar PS fields explicitly declared as String use exact label identity.
    Other PS values must be integers. No phase is inferred from a label on
    an unphased call.

    Rows with identical POS and REF and disjoint literal ALT lists are
    interpreted as one split site. A zero excludes the ALTs on its row.
    Two carried ALTs must occupy opposite copies, which can link phase
    sets. Other overlaps block projection.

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
    phases: list[Phase | None] = [None] * len(records)
    constraints: list[tuple[int, int, int]] = []
    declared: set[str] = set()
    order = sorted(range(len(records)), key=lambda i: records[i]["pos"])
    for i in order:
        row = records[i]
        if row["chrom"] != records[0]["chrom"] or chromosome_key(row["chrom"]) != chrom:
            return HaplotypeProjection((), unverified, "different_contigs", i)
        if row.get("reason"):
            return HaplotypeProjection((), unverified, row["reason"], i)
        parsed = _edit(row, i, start, reference)
        if isinstance(parsed, str):
            return HaplotypeProjection((), unverified, parsed, i)
        edit, phases[i] = parsed
        if edits and edit.start < edits[-1].stop:
            merged = _merge_split(edits[-1], edit, records, declared, constraints)
            if merged is None:
                return HaplotypeProjection((), unverified, "overlapping_records", i)
            edits[-1] = merged
        else:
            declared.clear()
            edits.append(edit)
    orientation = _orientations(edits, phases, constraints)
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
