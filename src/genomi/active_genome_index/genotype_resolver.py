from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from ..coordinates import chromosome_aliases
from ._agi_query import read_region
from .agi_bounds import evidence_exclusion
from .allele_depths import allele_depth_evidence
from .anchor_calls import AnchorCall, calls_conflict, reconcile_calls
from .agi_phase import PhaseSources
from .coordinate_build import ContigBounds
from .reference_quality import block_policy
from .array_genotypes import (
    array_genotype_bases,
    called_genotype_tokens,
    count_array_allele,
    is_array_genotype_record,
)
from .event_masks import CONFLICT, EventMasks
from .overlap_calls import (
    AGREE, MAX_LOCUS_RECORDS, UNRESOLVED,
    compare_overlaps, compare_projection,
)
from .filtering import call_sort_key, is_passing_call
from .observations import called_indices, format_observed_genotype, normalize_allele
from .phase_sets import Phase
from .record_kinds import RECORD_KIND_ARRAY_NO_CALL, RECORD_KIND_NO_CALL, is_reference_block_record
from .reference_coverage import conflicting_reference_sample, reference_issue


@dataclass(frozen=True)
class FastaIndexRow:
    name: str
    length: int
    offset: int
    line_bases: int
    line_width: int



class LocusResolver:
    """Resolve independent alleles on one reader connection with shared event masks."""

    def __init__(self, connection: sqlite3.Connection, bounds: ContigBounds):
        self._connection = connection
        self._bounds = bounds
        self._masks = EventMasks(connection)
        self._blocks = block_policy(connection)
        self._sources = PhaseSources.read(connection)
        row = connection.execute("select value from metadata where key = 'source_format'").fetchone()
        self._agi_format = json.loads(row["value"]) if row else None

    def resolve_locus_genotype(
        self,
        chrom: str,
        pos: int,
        ref: str,
        alt: str,
        *,
        reference_fasta: str | Path | None = None,
        min_depth: int = 10,
        min_genotype_quality: int = 20,
        include_allele_depths: bool = False,
        include_phase: bool = False,
        sample_index: int | None = None,
    ) -> dict[str, Any]:
        end = pos + len(ref) - 1
        records = read_region(
            self._connection, chrom, pos, end, variants_only=False, pass_only=False, limit=MAX_LOCUS_RECORDS + 1,
            sequencing_blocks=self._blocks, sample_index=sample_index,
        )
        if self._agi_format:
            for record in records:
                record["agi_source_format"] = self._agi_format
        support = resolve_locus_genotype_from_records(
            records, chrom, pos, ref, alt,
            bounds=self._bounds,
            sources=self._sources,
            reference_fasta=reference_fasta,
            event_mask=self._masks.reason(chrom, pos, end),
            min_depth=min_depth,
            min_genotype_quality=min_genotype_quality,
        )
        if include_allele_depths and support["sample_observation"].get("alt_allele_count"):
            anchors = [r for r in records if r["pos"] == pos]
            depths = allele_depth_evidence(anchors, ref=ref, alt=alt)
            if depths:
                support["allele_depths"] = depths
        if include_phase:
            site = support["site_observation"]
            bases = site.get("allele_bases") or []
            if len(bases) == 2 and bases[0] != bases[1]:
                sample = int((site.get("source_record") or {}).get("sample_index") or 0)
                phases: list[Phase] = []
                for row, call in _anchor_calls(records, pos, sources=self._sources).get(sample, []):
                    if not call.phase or sorted(call.bases) != sorted(bases):
                        continue
                    if reference_issue(row, min_depth=min_depth, min_genotype_quality=min_genotype_quality) is None:
                        phases.append(call.phase if bases[0] == call.bases[0] else call.phase[::-1])
                if phases:
                    site["allele_phases"] = list(dict.fromkeys(phases))
        return support


def resolve_locus_genotype_from_records(
    records: list[dict[str, Any]],
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    *,
    bounds: ContigBounds,
    sources: PhaseSources,
    reference_fasta: str | Path | None = None,
    min_depth: int = 10,
    min_genotype_quality: int = 20,
    event_mask: str | None = None,
) -> dict[str, Any]:
    """Resolve one target allele from already-fetched Active Genome Index records."""

    ref, alt = normalize_allele(ref), normalize_allele(alt)
    if not ref or not alt or ref == alt:
        raise ValueError("A target allele requires distinct REF and ALT values")
    exclusion = evidence_exclusion(bounds, chrom, pos, pos + len(ref) - 1, records)
    if exclusion or len(records) > MAX_LOCUS_RECORDS:
        # Neither an invalid span nor a partial set of calls can establish
        # an allele count. Keep the raw records available for inspection.
        support = _support_payload(
            "unknown", "genotype_support_unknown", exclusion or "Too many records overlap the locus.",
            record=None, alt_allele_count=None, matched_records=records,
            site_observation={
                "site_status": exclusion or "locus_records_truncated", "record_type": None,
                "reference_call_supported": False, "allele_bases": [],
            },
        )
        if exclusion:
            support.update(coverage_state="out_of_scope_for_input", reason=exclusion)
        return support
    span = [_normalize_record(record) for record in records]
    # A later row can contradict a multi-base call, but it cannot itself
    # supply a genotype or no-call at the requested starting position.
    records = [r for r in span if r["pos"] <= pos <= r["end"]]
    no_calls = [r for r in records if r["record_kind"] in (RECORD_KIND_NO_CALL, RECORD_KIND_ARRAY_NO_CALL)]
    if no_calls:
        target = [r for r in no_calls if r["pos"] == pos and r["ref"] == ref and alt in r["alts"]]
        return _classify_no_call_record(_best_record(target or no_calls), records=records)
    if event_mask:
        # Only a directly observed copy can survive an event mask. A different
        # alternate or a projected base must never support absence here.
        if event_mask == CONFLICT or not any(
            row.get("is_variant") and row["pos"] == pos and row["ref"] == ref
            and alt in _genotype_allele_bases(row["genotype"], ref, row["alts"])
            for row in records
        ):
            return _support_payload(
                "unknown", "genotype_support_unknown", event_mask,
                record=None, alt_allele_count=None, matched_records=records,
                site_observation={
                    "site_status": event_mask, "record_type": None,
                    "reference_call_supported": False, "allele_bases": [],
                },
            )
    consensus: dict[int, tuple[str, ...]] = {}
    if len(records) > 1:
        for sample, observations in _anchor_calls(records, pos, sources=sources).items():
            if len(observations) < 2:
                continue
            # Even an unmeasured passing GT can contradict a claim. Only
            # independently qualified variants can contribute new copies.
            calls = [call for _, call in observations]
            if calls_conflict(calls):
                return _conflicting_calls(records, calls)
            eligible = [
                call for row, call in observations if row.get("is_variant")
                and reference_issue(row, min_depth=min_depth, min_genotype_quality=min_genotype_quality) is None
            ]
            if len(eligible) > 1 and (resolved := reconcile_calls(eligible)):
                consensus[sample] = resolved
    array_records = [
        record
        for record in records
        if is_array_genotype_record(record)
        and int(record.get("pos") or 0) == int(pos)
    ]
    if array_records:
        record = _best_record(array_records)
        return _classify_array_record(
            record,
            target_ref=ref,
            target_alt=alt,
            records=records,
        )

    def preferred_call(rows: list[dict[str, Any]]) -> dict[str, Any]:
        return min(rows, key=lambda row: call_sort_key(
            row, min_depth=min_depth, min_genotype_quality=min_genotype_quality,
        ))

    exact_alt_records = [
        record
        for record in records
        if record.get("is_variant")
        and int(record.get("pos") or 0) == int(pos)
        and record.get("ref") == ref
        and alt in (record.get("alts") or [])
    ]
    if exact_alt_records:
        record = preferred_call(exact_alt_records)
        if len(span) > 1:
            overlap = compare_overlaps(span, pos, pos + len(ref) - 1, record.get("sample_index"), sources=sources)
            if overlap and overlap.status == "conflicting_genotypes":
                return _conflicting_calls(span, list(overlap.calls))
            if overlap and overlap.status == "reference_mismatch":
                return _reference_mismatch(record, span)
            if overlap == UNRESOLVED:
                return _unresolved_complex_projection(
                    record, span,
                    _site_observation(
                        record, matched_by="exact_variant", allele_bases=[], alt_allele_count=None,
                        reference_call_supported=False, status="complex_projection_unresolved",
                        limitation="overlapping_variant",
                    ),
                )
        return _classify_variant_record(
            record,
            target_ref=ref,
            target_alt=alt,
            min_depth=min_depth,
            min_genotype_quality=min_genotype_quality,
            matched_by="exact_variant",
            records=records,
            consensus=consensus.get(int(record.get("sample_index") or 0)),
        )

    overlapping_complex_variants = [
        record
        for record in records
        if record.get("is_variant")
        and int(record.get("pos") or 0) <= int(pos) <= int(record.get("end") or 0)
        and _record_has_complex_allele(record)
        # A different insertion at this exact anchor is an observed GT,
        # but it cannot be projected into a substitution or rule one out.
        and not (record["pos"] == pos and record["ref"] == ref and len(ref) == 1)
    ]
    if overlapping_complex_variants:
        record = preferred_call(overlapping_complex_variants)
        if len(records) > 1 and len(ref) == len(alt) == 1:
            conflict = _projection_conflict(records, record, pos, sources=sources)
            if conflict:
                return conflict
        return _classify_projected_variant_record(
            record,
            target_pos=pos,
            target_ref=ref,
            target_alt=alt,
            min_depth=min_depth,
            min_genotype_quality=min_genotype_quality,
            records=records,
        )

    same_site_variants = [
        record
        for record in records
        if record.get("is_variant") and int(record.get("pos") or 0) == int(pos)
    ]
    if same_site_variants:
        compatible = [row for row in same_site_variants if row.get("ref") == ref]
        if not compatible:
            return _reference_mismatch(_best_record(same_site_variants), records)
        record = preferred_call(compatible)
        return _classify_variant_record(
            record,
            target_ref=ref,
            target_alt=alt,
            min_depth=min_depth,
            min_genotype_quality=min_genotype_quality,
            matched_by="same_site_variant",
            records=records,
            consensus=consensus.get(int(record.get("sample_index") or 0)),
            limitation=(
                "A variant record exists at the site, but the exact target ref/alt was not observed in that row."
            ),
        )

    reference_blocks = [
        record
        for record in records
        if is_reference_block_record(record)
        and int(record.get("pos") or 0) <= int(pos) <= int(record.get("end") or 0)
    ]
    if reference_blocks:
        if (sample := conflicting_reference_sample(reference_blocks)) is not None:
            return _conflicting_calls(records, [
                AnchorCall(tuple(r["observed_alleles"]), r["ref"], tuple(r["alts"]), None)
                for r in reference_blocks if r["sample_index"] == sample
            ])
        # A passing block cannot fill a filtered, weak or unknown reference call.
        weak_blocks = [
            row for row in reference_blocks
            if reference_issue(row, min_depth=min_depth, min_genotype_quality=min_genotype_quality)
        ]
        candidates = weak_blocks or reference_blocks
        anchored = [r for r in candidates if r["pos"] == pos and len(r["ref"]) == 1]
        record = _best_record(anchored or candidates)
        return _classify_reference_record(
            record,
            target_chrom=chrom,
            target_pos=pos,
            target_ref=ref,
            target_alt=alt,
            reference_fasta=reference_fasta,
            min_depth=min_depth,
            min_genotype_quality=min_genotype_quality,
            records=records,
        )

    return _support_payload(
        "unknown",
        "genotype_support_unknown",
        "No VCF record covers this locus, so the data layer cannot distinguish homozygous reference from not callable.",
        record=None,
        alt_allele_count=None,
        matched_records=records,
        site_observation={
            "site_status": "not_represented",
            "record_type": None,
            "matched_by": None,
            "allele_bases": [],
            "reference_call_supported": False,
        },
    )


def _reference_mismatch(
    record: dict[str, Any], records: list[dict[str, Any]], reference_base: str | None = None
) -> dict[str, Any]:
    site = _site_observation(
        record, matched_by="overlapping_locus", allele_bases=[], alt_allele_count=None,
        reference_call_supported=False, status="reference_mismatch", limitation="reference_mismatch",
    )
    if reference_base:
        site["reference_base"] = reference_base
    return _support_payload(
        "unknown", "genotype_support_unknown", "reference_mismatch",
        record=record, alt_allele_count=None, matched_records=records,
        site_observation=site,
    )


def _classify_no_call_record(record: dict[str, Any], *, records: list[dict[str, Any]]) -> dict[str, Any]:
    return _support_payload(
        "no_call",
        "genotype_support_no_call",
        "A sample record covers this locus, but the genotype is missing or no-called.",
        record=record,
        alt_allele_count=None,
        matched_records=records,
        site_observation=_site_observation(
            record,
            matched_by="no_call",
            record_type="consumer_array" if is_array_genotype_record(record) else None,
            allele_bases=[],
            alt_allele_count=None,
            reference_call_supported=False,
            status="no_call",
            limitation="No-called genotypes cannot support observed alternate, absence, or reference claims.",
        ),
    )


def _anchor_calls(
    records: list[dict[str, Any]], pos: int, *, sources: PhaseSources,
) -> dict[int, list[tuple[dict[str, Any], AnchorCall]]]:
    """Compare passing calls per sample, including explicit zero-copy rows."""
    by_sample: dict[int, list[tuple[dict[str, Any], AnchorCall]]] = {}
    for row in records:
        if row.get("pos") != pos or not is_passing_call(row.get("filter"), row.get("sample")):
            continue
        genotype = str(row.get("genotype") or "")
        if is_array_genotype_record(row):
            bases = array_genotype_bases(row)
            call = AnchorCall(tuple(bases or ()), None, (), None)
        else:
            if not (row.get("is_variant") or is_reference_block_record(row)):
                continue
            alleles = _genotype_allele_bases(genotype, row["ref"], row["alts"])
            call = AnchorCall(
                tuple(alleles), row["ref"], tuple(row["alts"]),
                sources.links(row, row.get("sample") or {}),
            )
        if call.bases:
            sample = int(row.get("sample_index") or 0)
            by_sample.setdefault(sample, []).append((row, call))
    return by_sample


def _conflicting_calls(records: list[dict[str, Any]], calls: list[AnchorCall]) -> dict[str, Any]:
    observed = {"/".join(sorted(call.bases)) for call in calls}
    limitation = "Conflicting genotypes at the same locus."
    if len(observed) == 1:
        limitation = "The allele counts agree, but the phased calls assign different alleles to the same copy."
        phased = {"|".join(call.bases) for call in calls if call.phase is not None}
        if len(phased) > 1:
            observed = phased
    return _support_payload(
        "unknown", "genotype_support_unknown", limitation,
        record=None, alt_allele_count=None, matched_records=records,
        site_observation={
            "site_status": "conflicting_genotypes",
            "record_type": "consumer_array" if all(call.ref is None for call in calls) else "variant",
            "reference_call_supported": False, "allele_bases": [],
            "observed_genotypes": sorted(observed),
        },
    )


def _projection_conflict(
    records: list[dict[str, Any]], selected: dict[str, Any], pos: int, *, sources: PhaseSources,
) -> dict[str, Any] | None:
    """A single source row must support the full projected genotype."""
    overlap = compare_projection(records, pos, selected.get("sample_index"), sources=sources)
    if overlap is None:
        return None
    if overlap.status == "reference_mismatch":
        return _reference_mismatch(selected, records)
    if overlap.status == "conflicting_genotypes":
        return _conflicting_calls(records, list(overlap.calls))
    if overlap.status == AGREE:
        bases = _project_genotype_bases_at_locus(
            selected["genotype"], selected["ref"], selected["alts"],
            record_pos=selected["pos"], target_pos=pos,
        )
        if sorted(bases) == sorted(overlap.calls[0].bases):
            return None
    # Comparing already sliced rows can conceal inconsistent phases or
    # collapse two different original alleles to a single observed copy.
    return _unresolved_complex_projection(
        selected, records, _site_observation(
            selected, matched_by="overlapping_variant_projection", allele_bases=[], alt_allele_count=None,
            reference_call_supported=False, status="complex_projection_unresolved",
            limitation="overlapping_variant", record_type="complex_projection",
        ),
    )


def _normalize_record(record: dict[str, Any]) -> dict[str, Any]:
    payload = dict(record)
    if "alts" not in payload:
        alt = str(payload.get("alt") or "")
        payload["alts"] = alt.split(",") if alt and alt != "." else []
    if not is_array_genotype_record(payload):
        payload.setdefault("end", payload.get("pos"))
        payload["alts"] = [normalize_allele(alt) for alt in payload["alts"] or []]
        if payload.get("ref"):
            payload["ref"] = normalize_allele(payload["ref"])
        indices = called_indices(str(payload.get("genotype") or ""), payload["alts"])
        if not indices or (is_reference_block_record(payload) and any(indices)):
            payload.update(record_kind=RECORD_KIND_NO_CALL, is_variant=False)
    return payload


def _classify_variant_record(
    record: dict[str, Any],
    *,
    target_ref: str,
    target_alt: str,
    min_depth: int,
    min_genotype_quality: int,
    matched_by: str,
    records: list[dict[str, Any]],
    consensus: tuple[str, ...] | None = None,
    limitation: str | None = None,
) -> dict[str, Any]:
    weak_reason = _weak_call_reason(record, min_depth=min_depth, min_genotype_quality=min_genotype_quality)
    genotype = str(record.get("genotype") or "")
    alts = [str(alt) for alt in (record.get("alts") or [])]
    allele_bases = _genotype_allele_bases(genotype, str(record.get("ref") or ""), alts)
    merged = (
        consensus is not None and tuple(sorted(allele_bases)) != consensus and weak_reason is None
        and record.get("depth") is not None and record.get("genotype_quality") is not None
    )
    if merged:
        allele_bases = list(consensus)
    alt_allele_count = allele_bases.count(target_alt)
    site_observation = _site_observation(
        record,
        matched_by=matched_by,
        allele_bases=allele_bases,
        alt_allele_count=alt_allele_count,
        reference_call_supported=(
            alt_allele_count == 0
            and str(record.get("ref") or "") == target_ref
            and bool(allele_bases)
            and all(base == target_ref for base in allele_bases)
            and weak_reason is None
        ),
        status="variant",
        limitation=limitation,
    )
    if merged:
        # The selected GT indexes only its own ALT vector. Preserve it under
        # source_record, but never invent a phase across independent rows.
        site_observation["observed_genotype"] = "/".join(allele_bases)
    if len(records) > 1:
        # A weak split call cannot supply a confirmed copy. Its alternate
        # can still contradict a downstream two-allele marker model.
        additional = {
            base for row in records
            if row.get("is_variant") and row["pos"] == record["pos"]
            and row.get("sample_index") == record.get("sample_index") and row["ref"] == record["ref"]
            and is_passing_call(row.get("filter"), row.get("sample"))
            for base in row.get("observed_alleles") or []
            if base != row["ref"] and base not in allele_bases
        }
        if additional:
            site_observation["unconfirmed_alternate_alleles"] = sorted(additional)
    if target_alt not in alts and {target_alt, target_ref, *allele_bases} - {"A", "C", "G", "T"}:
        site_observation.update(reference_call_supported=False, alt_allele_count=None)
        return _support_payload(
            "unknown", "genotype_support_unknown", "The requested allele is outside the observed allele model.",
            record=record, alt_allele_count=None, matched_records=records, site_observation=site_observation,
        )
    return _call_support(
        record, records, site_observation, alt_allele_count, weak_reason,
        absent=limitation or "The site is represented, but this target alternate allele is not carried by the sample.",
        present="The observed alternate allele passes filter and meets DP/GQ thresholds.",
    )


def _classify_projected_variant_record(
    record: dict[str, Any],
    *,
    target_pos: int,
    target_ref: str,
    target_alt: str,
    min_depth: int,
    min_genotype_quality: int,
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    weak_reason = _weak_call_reason(record, min_depth=min_depth, min_genotype_quality=min_genotype_quality)
    genotype = str(record.get("genotype") or "")
    alts = [str(alt) for alt in (record.get("alts") or [])]
    offset = target_pos - int(record["pos"])
    record_ref = str(record.get("ref") or "")
    if record_ref[offset : offset + len(target_ref)] != target_ref:
        return _reference_mismatch(record, records, record_ref[offset : offset + len(target_ref)])
    allele_bases = _project_genotype_bases_at_locus(
        genotype,
        str(record.get("ref") or ""),
        alts,
        record_pos=int(record.get("pos") or 0),
        target_pos=target_pos,
    )
    site_observation = _site_observation(
        record,
        matched_by="overlapping_variant_projection",
        allele_bases=allele_bases,
        alt_allele_count=None,
        reference_call_supported=False,
        status="complex_projection",
        limitation=None,
        record_type="complex_projection",
    )
    if len(target_ref) != 1 or len(target_alt) != 1 or not allele_bases:
        return _unresolved_complex_projection(record, records, site_observation)
    allowed = {target_ref, target_alt}
    if any(base not in allowed for base in allele_bases):
        site_observation["site_status"] = "complex_projection_conflict"
        return _support_payload(
            "unknown",
            "genotype_support_unknown",
            "The overlapping complex variant projects to bases outside the requested ref/alt alleles.",
            record=record,
            alt_allele_count=None,
            matched_records=records,
            site_observation=site_observation,
        )
    alt_allele_count = sum(1 for base in allele_bases if base == target_alt)
    site_observation["alt_allele_count"] = alt_allele_count
    site_observation["reference_call_supported"] = (
        alt_allele_count == 0
        and all(base == target_ref for base in allele_bases)
        and weak_reason is None
    )
    return _call_support(
        record, records, site_observation, alt_allele_count, weak_reason,
        absent="An overlapping complex variant record projects to the reference allele at this target site.",
        present="An overlapping complex variant record unambiguously projects to the target alternate allele.",
    )


def _call_support(
    record: dict[str, Any], records: list[dict[str, Any]], site_observation: dict[str, Any],
    alt_allele_count: int, weak_reason: str | None, *, absent: str, present: str,
) -> dict[str, Any]:
    """Apply one evidence floor to direct and projected sequence calls."""
    if weak_reason is not None:
        status, limitation = "weak", weak_reason
    elif record.get("depth") is None or record.get("genotype_quality") is None:
        status, limitation = "unknown", "DP or GQ is missing from the callset."
    elif alt_allele_count == 0:
        status, limitation = "not_observed", absent
    else:
        status, limitation = "supported", present
    if status != "not_observed":
        site_observation["reference_call_supported"] = False
    return _support_payload(
        status, f"genotype_support_{status}", limitation,
        record=record, alt_allele_count=alt_allele_count,
        matched_records=records, site_observation=site_observation,
    )


def _unresolved_complex_projection(
    record: dict[str, Any],
    records: list[dict[str, Any]],
    site_observation: dict[str, Any],
) -> dict[str, Any]:
    site_observation["site_status"] = "complex_projection_unresolved"
    return _support_payload(
        "unknown",
        "genotype_support_unknown",
        "An overlapping complex variant record covers this locus, but it could not be projected to a simple requested base genotype.",
        record=record,
        alt_allele_count=None,
        matched_records=records,
        site_observation=site_observation,
    )


def _classify_reference_record(
    record: dict[str, Any],
    *,
    target_chrom: str,
    target_pos: int,
    target_ref: str,
    target_alt: str,
    reference_fasta: str | Path | None,
    min_depth: int,
    min_genotype_quality: int,
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    genotype = str(record.get("genotype") or "")
    anchored = record["pos"] == target_pos and len(record["ref"]) == 1
    reference_base = record["ref"] if anchored else None
    if reference_fasta is not None:
        blocks = [r for r in records if is_reference_block_record(r) and r["sample_index"] == record["sample_index"]]
        positions = {target_pos, *(r["pos"] for r in blocks)}
        bases = _reference_bases(Path(reference_fasta), target_chrom, positions)
        for block in blocks:
            base = bases.get(block["pos"])
            if base is not None and base != block["ref"][0]:
                return _reference_mismatch(block, records)
            offset = target_pos - block["pos"]
            if offset < len(block["ref"]) and target_pos in bases and bases[target_pos] != block["ref"][offset]:
                return _reference_mismatch(block, records)
        if len(bases) != len(positions):
            reference_base = None
        elif not anchored:
            reference_base = bases[target_pos]
    if reference_base is None:
        return _support_payload(
            "unknown",
            "genotype_support_unknown",
            "A gVCF reference block covers this locus, but the exact interior reference base was not resolved.",
            record=record,
            alt_allele_count=None,
            matched_records=records,
            site_observation=_site_observation(
                record,
                matched_by="reference_block_unresolved",
                allele_bases=[],
                alt_allele_count=None,
                reference_call_supported=False,
                status="reference_block_unresolved",
                limitation="Pass a matching --reference-fasta to resolve interior gVCF reference-block bases.",
            ),
        )
    if reference_base != target_ref:
        return _reference_mismatch(record, records, reference_base)
    allele_bases = [reference_base] * len(called_indices(genotype, []))
    issue = reference_issue(record, min_depth=min_depth, min_genotype_quality=min_genotype_quality)
    reference_supported = target_alt not in allele_bases and issue is None
    site_observation = _site_observation(
        record,
        matched_by="reference_block",
        allele_bases=allele_bases,
        alt_allele_count=0,
        reference_call_supported=reference_supported,
        status=("haploid_reference" if len(allele_bases) == 1 else "homozygous_reference")
        if reference_supported else "reference_block_weak",
        limitation=issue,
    )
    site_observation["reference_base"] = reference_base
    site_observation["reference_base_source"] = "record_ref" if anchored else "reference_fasta"
    if issue in {"missing_depth", "missing_genotype_quality"}:
        return _support_payload(
            "unknown", "genotype_support_unknown", issue,
            record=record, alt_allele_count=0, matched_records=records,
            site_observation=site_observation,
        )
    if not reference_supported:
        return _support_payload(
            "weak",
            "genotype_support_weak",
            "A reference/nonvariant record covers this locus, but call quality does not support a reference inference.",
            record=record,
            alt_allele_count=0,
            matched_records=records,
            site_observation=site_observation,
        )
    return _support_payload(
        "not_observed",
        "genotype_support_not_observed",
        "An unfiltered reference block covers this locus and supports a reference observation for the target site.",
        record=record,
        alt_allele_count=0,
        matched_records=records,
        site_observation=site_observation,
    )


def _reference_bases(fasta_path: Path, chrom: str, positions: set[int]) -> dict[int, str]:
    """Read the target and all covering anchors from the same FASTA sequence."""
    fai_path = Path(f"{fasta_path}.fai")
    if not fai_path.exists():
        return _reference_bases_sequential(fasta_path, chrom, positions)
    with fasta_path.open("rb") as handle, fai_path.open("r", encoding="utf-8") as index:
        # During an upgrade the alias may switch between these two opens.
        # Once both descriptors agree, publication cannot change either file.
        if not os.path.samestat(os.fstat(handle.fileno()), fasta_path.stat()):
            return {}
        wanted = set(chromosome_aliases(chrom))
        candidates = [row for row in _read_fai(index) if row.name in wanted]
        if len(candidates) != 1:
            return {}
        row = candidates[0]
        bases = {}
        for pos in positions:
            if pos < 1 or pos > row.length or row.line_bases <= 0:
                continue
            line, column = divmod(pos - 1, row.line_bases)
            byte_offset = row.offset + line * row.line_width + column
            handle.seek(byte_offset)
            base = handle.read(1).decode("ascii", errors="ignore").upper()
            if base in {"A", "C", "G", "T"}:
                bases[pos] = base
    return bases


def _read_fai(handle: TextIO) -> list[FastaIndexRow]:
    rows = []
    for line in handle:
        if not line.strip():
            continue
        name, length, offset, line_bases, line_width = line.rstrip("\n").split("\t")[:5]
        rows.append(FastaIndexRow(
            name=name,
            length=int(length),
            offset=int(offset),
            line_bases=int(line_bases),
            line_width=int(line_width),
        ))
    return rows


def _reference_bases_sequential(fasta_path: Path, chrom: str, positions: set[int]) -> dict[int, str]:
    wanted = set(chromosome_aliases(chrom))
    found = selected = False
    observed = 0
    pending = sorted(positions, reverse=True)
    bases = {}
    with fasta_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            if line.startswith(">"):
                name = line[1:].split(maxsplit=1)
                if not name:
                    return {}
                selected = name[0] in wanted
                if selected and found:
                    return {}
                found |= selected
                observed = 0
                continue
            if not selected or not pending:
                continue
            while pending and pending[-1] <= observed + len(line):
                pos = pending.pop()
                base = line[pos - observed - 1].upper()
                if base in {"A", "C", "G", "T"}:
                    bases[pos] = base
            observed += len(line)
    return bases


def _support_payload(
    status: str,
    evidence_class: str,
    limitation: str,
    *,
    record: dict[str, Any] | None,
    alt_allele_count: int | None,
    matched_records: list[dict[str, Any]],
    site_observation: dict[str, Any],
) -> dict[str, Any]:
    observation = {
        "observed": status in {"supported", "weak", "unknown"} and bool(alt_allele_count),
        "target_alt_observed": bool(alt_allele_count),
        "genotype": record.get("genotype") if record else None,
        "zygosity": _zygosity(record.get("genotype") if record else None, alt_allele_count),
        "alt_allele_count": alt_allele_count,
        "filter": record.get("filter") if record else None,
        "depth": record.get("depth") if record else None,
        "genotype_quality": record.get("genotype_quality") if record else None,
        "agi_source_format": record.get("agi_source_format") if record else None,
        **site_observation,
        "limitation": limitation,
    }
    accepted: list[str] = []
    if status == "supported":
        accepted = ["sample_observation", "genotype_support_supported"]
    elif observation.get("reference_call_supported"):
        accepted = ["reference_inference_or_assay_completeness"]
    return {
        "support_status": status,
        "evidence_class": evidence_class,
        "accepted_report_evidence_classes": accepted,
        "sample_observation": observation,
        "matched_records": matched_records[:20],
        **({"matched_records_truncated": True} if len(matched_records) > 20 else {}),
        "site_observation": site_observation,
    }


def _site_observation(
    record: dict[str, Any],
    *,
    matched_by: str,
    allele_bases: list[str],
    alt_allele_count: int | None,
    reference_call_supported: bool,
    status: str,
    limitation: str | None,
    record_type: str | None = None,
) -> dict[str, Any]:
    return {
        "site_status": status,
        "record_type": record_type or record.get("record_kind") or ("variant" if record.get("is_variant") else "reference_block"),
        "matched_by": matched_by,
        "allele_bases": allele_bases,
        "observed_genotype": format_observed_genotype(str(record.get("genotype") or ""), allele_bases),
        "alt_allele_count": alt_allele_count,
        "reference_call_supported": reference_call_supported,
        "source_record": _compact_record(record),
        "limitation": limitation,
    }


def _compact_record(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "chrom": record.get("chrom"),
        "pos": record.get("pos"),
        "end": record.get("end"),
        "id": record.get("id"),
        "sample_index": record.get("sample_index"),
        "sample_name": record.get("sample_name"),
        "ref": record.get("ref"),
        "alt": record.get("alt"),
        "alts": record.get("alts"),
        "filter": record.get("filter"),
        **({"genotype_filter": ft} if (ft := (record.get("sample") or {}).get("FT")) else {}),
        "record_kind": record.get("record_kind"),
        **({"reference_quality_basis": basis} if (basis := record.get("reference_quality_basis")) else {}),
        "agi_source_format": record.get("agi_source_format"),
        "genotype": record.get("genotype"),
        "depth": record.get("depth"),
        "genotype_quality": record.get("genotype_quality"),
    }


def _best_record(records: list[dict[str, Any]]) -> dict[str, Any]:
    return min(records, key=call_sort_key)


def _classify_array_record(
    record: dict[str, Any],
    *,
    target_ref: str,
    target_alt: str,
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    array_dosage = count_array_allele(record, target_allele=target_alt, allowed_alleles=[target_ref, target_alt])
    allele_bases = [str(base) for base in array_dosage.get("allele_bases") or []]
    alt_allele_count = int(array_dosage["dosage"]) if array_dosage["status"] == "matched" else None
    site_observation = _site_observation(
        record,
        matched_by="consumer_array_letter_genotype",
        allele_bases=allele_bases,
        alt_allele_count=alt_allele_count,
        reference_call_supported=False,
        status="consumer_array_observation",
        limitation=(
            "Consumer genotype arrays provide observed allele letters at assayed loci, without sequencing "
            "depth, genotype quality, or reference-block callability."
        ),
        record_type="consumer_array",
    )
    if array_dosage["status"] != "matched":
        reason = str(array_dosage.get("reason") or "unparseable_array_genotype")
        if reason == "missing_genotype":
            return _support_payload(
                "no_call",
                "genotype_support_no_call",
                "The consumer-array record exists at this site, but the genotype is missing or no-called.",
                record=record,
                alt_allele_count=None,
                matched_records=records,
                site_observation=site_observation,
            )
        return _support_payload(
            "unknown",
            "genotype_support_unknown",
            "The consumer-array genotype at this site cannot be resolved against the requested single-base ref/alt allele model.",
            record=record,
            alt_allele_count=None,
            matched_records=records,
            site_observation=site_observation,
        )
    if alt_allele_count == 0:
        return _support_payload(
            "not_observed",
            "genotype_support_not_observed",
            "The consumer-array genotype at this assayed site does not include the requested alternate allele.",
            record=record,
            alt_allele_count=0,
            matched_records=records,
            site_observation=site_observation,
        )
    return _support_payload(
        "unknown",
        "genotype_support_unknown",
        "The requested alternate allele is present in consumer-array genotype data, but array sources do not provide sequencing depth or genotype quality.",
        record=record,
        alt_allele_count=alt_allele_count,
        matched_records=records,
        site_observation=site_observation,
    )


def _record_has_complex_allele(record: dict[str, Any]) -> bool:
    ref = str(record.get("ref") or "")
    alts = [str(alt) for alt in record.get("alts") or []]
    return len(ref) != 1 or any(len(alt) != 1 for alt in alts)


def _project_genotype_bases_at_locus(
    genotype: str,
    ref: str,
    alts: list[str],
    *,
    record_pos: int,
    target_pos: int,
) -> list[str]:
    offset = target_pos - record_pos
    if not 0 <= offset < len(ref):
        return []
    allele_bases: list[str] = []
    for allele in _genotype_allele_bases(genotype, ref, alts):
        # Only substitutions preserve base offsets. A simple, left-anchored
        # deletion also identifies its deleted suffix. Inserted bases and
        # mixed length-changing replacements have no such correspondence.
        if len(allele) != len(ref) and not ref.startswith(allele):
            return []
        if offset >= len(allele):
            allele_bases.append("-")
            continue
        base = allele[offset].upper()
        if base not in {"A", "C", "G", "T"}:
            return []
        allele_bases.append(base)
    return allele_bases


def _genotype_allele_bases(genotype: str, ref: str, alts: list[str]) -> list[str]:
    alleles = [ref, *alts]
    return [alleles[i] for i in called_indices(genotype, alts)]


def _weak_call_reason(record: dict[str, Any], *, min_depth: int, min_genotype_quality: int) -> str | None:
    if not is_passing_call(record.get("filter"), record.get("sample")):
        return "The genotype has a non-PASS VCF filter."
    depth = _optional_int(record.get("depth"))
    genotype_quality = _optional_int(record.get("genotype_quality"))
    if depth is not None and depth < min_depth:
        return "The genotype is below the minimum read-depth threshold."
    if genotype_quality is not None and genotype_quality < min_genotype_quality:
        return "The genotype is below the minimum genotype-quality threshold."
    return None


def _zygosity(genotype: Any, alt_allele_count: int | None) -> str:
    if alt_allele_count is None:
        return "unknown"
    alleles = called_genotype_tokens(genotype)
    ploidy = len(alleles)
    if ploidy == 1:
        return "haploid_alternate" if alt_allele_count else "haploid_reference_or_other_alternate"
    if alt_allele_count == 0:
        return "reference_or_other_alternate"
    if ploidy and alt_allele_count >= ploidy:
        return "homozygous_alternate"
    return "heterozygous"


def _optional_int(value: Any) -> int | None:
    if value in (None, "", "."):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
