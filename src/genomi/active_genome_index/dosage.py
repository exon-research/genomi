from __future__ import annotations

from collections import defaultdict
import sqlite3
from typing import Any

from ..coordinates import chromosome_aliases, chromosome_key
from .agi_bounds import evidence_exclusion, read_agi_bounds
from .anchor_calls import AnchorCall, reconcile_calls
from .array_genotypes import array_genotype_bases, count_array_allele, is_array_genotype_record
from .agi_phase import PhaseSources
from .coordinate_build import ContigBounds
from .dosage_evidence import excluded, matched, missing
from .dosage_records import fetch_panel_records, span_anchors
from .event_masks import CONFLICT, EventMasks
from .filtering import call_sort_key, is_passing_call, is_passing_filter
from .observations import called_indices
from .overlap_calls import AGREE, MAX_LOCUS_RECORDS, compare_overlaps
from .reference_coverage import conflicting_reference_sample
from .reference_quality import BlockPolicy, block_policy
from .primary_reference import PrimaryReference
from .vcf import alt_is_reference_only
from .record_kinds import (
    RECORD_KIND_ARRAY_NO_CALL,
    RECORD_KIND_NO_CALL,
    RECORD_KIND_REFERENCE_BLOCK,
    RECORD_KIND_VARIANT_CALL,
)

JsonObject = dict[str, Any]


def dosage_for_variants(
    connection: sqlite3.Connection,
    variants: list[JsonObject],
    *,
    bounds: ContigBounds | None = None,
    skip_ambiguous_palindromic: bool = True,
    reference: PrimaryReference | None = None,
) -> list[JsonObject]:
    """Preserve panel order and repetitions while bounding transient locus lookups."""
    if bounds is None:
        _, bounds = read_agi_bounds(connection)
    masks = EventMasks(connection)
    sources = PhaseSources.read(connection)
    results: list[JsonObject] = [{}] * len(variants)

    def resolve(indices: list[int] | range, bases: bytearray | None) -> None:
        for start in range(0, len(indices), 32768):
            group = indices[start:start + 32768]
            batch = _batch(
                connection, [variants[i] for i in group], masks, bounds,
                skip_ambiguous_palindromic, bases, sources=sources,
            )
            for i, result in zip(group, batch, strict=True):
                results[i] = result

    if reference is None:
        resolve(range(len(variants)), None)
        return results
    groups: dict[str, list[int]] = defaultdict(list)
    for i, variant in enumerate(variants):
        groups[chromosome_key(str(variant["chrom"]))].append(i)
    for key, bases in reference.sequences(set(groups)):
        resolve(groups.pop(key), bases)
        del bases
    for indices in groups.values():
        resolve(indices, None)
    return results


def _batch(
    connection: sqlite3.Connection, variants: list[JsonObject], masks: EventMasks, bounds: ContigBounds,
    skip_ambiguous_palindromic: bool, bases: bytearray | None, *, sources: PhaseSources,
) -> list[JsonObject]:
    results: list[JsonObject | None] = [None] * len(variants)
    candidates_per_variant: list[list[str]] = []
    sites: list[tuple[str, int]] = []
    sites_seen: set[tuple[str, int]] = set()

    for i, variant in enumerate(variants):
        if skip_ambiguous_palindromic and variant.get("palindromic") and not variant.get("harmonized"):
            results[i] = excluded(variant, "ambiguous_palindromic_unharmonized")
            candidates_per_variant.append([])
            continue
        other = variant.get("other_allele")
        if other and str(other).upper() == str(variant["effect_allele"]).upper():
            results[i] = excluded(variant, "identical_score_alleles")
            candidates_per_variant.append([])
            continue
        pos = int(variant["pos"])
        # Retain out-of-scope records for inspection when SQLite can represent
        # their anchors. Larger Python integers cannot be bound to a query.
        if not -(2**63) <= pos < 2**63:
            reason = bounds.span_exclusion(str(variant["chrom"]), pos, pos)
            results[i] = excluded(variant, reason or "invalid_coordinate")
            candidates_per_variant.append([])
            continue
        candidates = chromosome_aliases(str(variant["chrom"]))
        candidates_per_variant.append(candidates)
        for candidate in candidates:
            key = (candidate, pos)
            if key in sites_seen:
                continue
            sites_seen.add(key)
            sites.append(key)

    if not sites:
        for i, variant in enumerate(variants):
            if results[i] is None:
                results[i] = missing(variant, "no_record_at_locus")
        return [item for item in results if item is not None]

    blocks = block_policy(connection)
    records_by_key = fetch_panel_records(connection, sites, blocks)

    for i, variant in enumerate(variants):
        if results[i] is not None:
            continue
        pos = int(variant["pos"])
        # Either score allele can be REF. Without an explicit reference, use
        # only the indexed anchor's literal REF, never a long inserted ALT.
        reference = variant.get("reference_allele")
        width = len(reference) if reference else 1
        seen_records: set[tuple[int, int]] = set()
        candidate_records: list[JsonObject] = []
        for candidate in candidates_per_variant[i]:
            for record in records_by_key.get((candidate, pos), ()):
                dedupe = (int(record["offset"]), int(record["sample_index"]))
                if dedupe in seen_records:
                    continue
                seen_records.add(dedupe)
                candidate_records.append(record)
                if not reference and record["pos"] == pos:
                    width = max(width, len(record["ref"] or ""))
        end = pos + width - 1
        if reason := evidence_exclusion(bounds, str(variant["chrom"]), pos, end, candidate_records):
            results[i] = excluded(variant, reason, record=candidate_records[0] if len(candidate_records) == 1 else None)
            continue
        if width > 1 and candidate_records:
            issue = _span_issue(connection, variant, pos, end, candidate_records, bounds, blocks, sources=sources)
            if issue:
                results[i] = issue
                continue
        mask = masks.reason(str(variant["chrom"]), pos, end)
        if mask:
            no_call = next((r for r in candidate_records if r["record_kind"] in (
                RECORD_KIND_NO_CALL, RECORD_KIND_ARRAY_NO_CALL
            )), None)
            if no_call:
                results[i] = missing(variant, "no_call", record=no_call)
                continue
            if mask == CONFLICT:
                results[i] = excluded(variant, mask)
                continue
            alleles = {str(variant.get(k) or "").upper() for k in ("effect_allele", "other_allele")}
            if not any(
                r["record_kind"] == RECORD_KIND_VARIANT_CALL and r["pos"] == pos and
                any(base != r["ref"] and base in alleles for base in r["observed_alleles"])
                for r in candidate_records
            ):
                results[i] = missing(variant, mask)
                continue
        if not candidate_records:
            results[i] = missing(variant, "no_record_at_locus")
            continue
        results[i] = _resolve_dosage(candidate_records, variant, bases, sources=sources)

    return [item for item in results if item is not None]


def _identity(record: JsonObject, variant: JsonObject) -> tuple[str, list[str]]:
    """Compare called alleles across overlapping records, independent of GT order."""
    if is_array_genotype_record(record):
        return "", sorted(array_genotype_bases(record) or [])
    if record["pos"] != int(variant["pos"]) or record.get("reference_base_source") == "supplied_allele":
        ref = str(record.get("reference_base") or variant["reference_allele"]).upper()
        return ref, [ref] * len(called_indices(record["genotype"], []))
    ref = record["ref"].upper()
    alts = [allele.upper() for allele in record["alts"]]
    indices = called_indices(record["genotype"], alts)
    return ref, sorted(ref if i == 0 else alts[i - 1] for i in indices)


def _resolve_dosage(
    records: list[JsonObject], variant: JsonObject, bases: bytearray | None, *, sources: PhaseSources,
) -> JsonObject:
    """Use concordant calls only. A span is never a second point genotype."""
    for record in records:
        if record["record_kind"] in (RECORD_KIND_NO_CALL, RECORD_KIND_ARRAY_NO_CALL):
            return missing(variant, "no_call", record=record)
    if len(records) > 1:
        blocks = [r for r in records if r["record_kind"] == RECORD_KIND_REFERENCE_BLOCK]
        if conflicting_reference_sample(blocks) is not None:
            return excluded(variant, "conflicting_genotype_calls")
        has_variant = any(r["record_kind"] == RECORD_KIND_VARIANT_CALL for r in records)
        if (has_variant or _split_reference_alts(blocks, variant)) and all(
            r["pos"] == int(variant["pos"]) and r["sample_index"] == records[0]["sample_index"]
            and not is_array_genotype_record(r) for r in records
        ):
            return _anchor_dosage(records, variant, bases, sources)
    match = None
    gap = None
    reference = ""
    observed = None
    for record in records:
        kind = record["record_kind"]
        if record["pos"] != int(variant["pos"]) and kind != RECORD_KIND_REFERENCE_BLOCK:
            return missing(variant, "overlapping_variant", record=record)
        resolved = _dosage_from_record(record, variant, bases)
        if resolved["status"] == "excluded":
            return resolved
        if resolved["status"] == "missing":
            gap = resolved
            continue
        if len(records) > 1:
            # The matched copy retains the resolved base, not the original
            # block anchor. Equal effect counts alone can hide two genotypes.
            ref, alleles = _identity(
                {**record, **resolved["record"]}, variant,
            )
            if ((ref and reference and ref != reference)
                    or (observed is not None and observed != alleles)):
                return excluded(variant, "conflicting_genotype_calls")
            reference = ref or reference
            observed = alleles
        if match is None:
            match = resolved
    if match and gap:
        # A point call cannot verify the reference base of another record.
        # Preserve that uncertainty until both calls can be compared.
        if gap["reason"] in {"unresolved_reference_base", "unconfirmed_reference_block", "zero_depth_reference_block"}:
            return gap
        return excluded(variant, "conflicting_genotype_calls")
    return match or gap or missing(variant, "alleles_not_observed_at_locus")


def _split_reference_alts(blocks: list[JsonObject], variant: JsonObject) -> bool:
    """Check the union of literal ALT declarations on agreeing zero GTs."""
    if len(blocks) < 2:
        return False
    ref = str(variant.get("reference_allele") or blocks[0]["ref"]).upper()
    # Only combine declarations against the same literal REF. A supplied
    # reference spanning several blocks cannot change what an ALT means.
    if set(ref) - set("ACGT") or any(r["ref"] != ref for r in blocks):
        return False
    return any(not alt_is_reference_only(row["alt"]) for row in blocks)


def _anchor_dosage(
    records: list[JsonObject], variant: JsonObject, bases: bytearray | None, sources: PhaseSources,
) -> JsonObject:
    """Reconcile split GTs before applying the score's allowed allele set."""
    effect = str(variant["effect_allele"]).upper()
    other = str(variant.get("other_allele") or "").upper()
    calls = []
    for row in records:
        checked = _sequence_alleles(row, variant, bases, effect, other)
        if isinstance(checked, dict):
            return checked
        _, ref, alts, alleles = checked
        calls.append(AnchorCall(
            tuple(alleles), ref, tuple(alts), sources.links(row, row["sample"] or {}),
        ))
    genotype = reconcile_calls(calls)
    if genotype is None:
        return excluded(variant, "conflicting_genotype_calls")
    declared = {a for call in calls for a in (call.ref, *call.alts) if a}
    selected = min(records, key=lambda r: (
        r["record_kind"] != RECORD_KIND_VARIANT_CALL,
        effect not in r["alts"], other not in r["alts"], call_sort_key(r),
    ))
    evidence = {**selected, "additional_call_records": [r for r in records if r is not selected]}
    return _called_dosage(variant, evidence, genotype, declared, effect, other)


def dosage_for_variant(
    connection: sqlite3.Connection,
    variant: JsonObject,
    *,
    skip_ambiguous_palindromic: bool = True,
) -> JsonObject:
    return dosage_for_variants(
        connection,
        [variant],
        skip_ambiguous_palindromic=skip_ambiguous_palindromic,
    )[0]


def _span_issue(
    connection: sqlite3.Connection, variant: JsonObject, pos: int, end: int,
    records: list[JsonObject], bounds: ContigBounds, blocks: BlockPolicy, *, sources: PhaseSources,
) -> JsonObject | None:
    """Check additional anchors only for score terms consuming several bases."""
    chrom = str(variant["chrom"])
    span = span_anchors(connection, chrom, pos, end, blocks, limit=MAX_LOCUS_RECORDS + 1)
    if reason := evidence_exclusion(bounds, chrom, pos, end, span):
        return excluded(variant, reason)
    if len(span) > MAX_LOCUS_RECORDS:
        return missing(variant, "locus_records_truncated")
    later = [row for row in span if row["pos"] > pos]
    for row in later:
        if row["record_kind"] in (RECORD_KIND_NO_CALL, RECORD_KIND_ARRAY_NO_CALL):
            return missing(variant, "no_call", record=row)
    if later:
        for sample in {row["sample_index"] for row in records}:
            overlap = compare_overlaps(span, pos, end, sample, sources=sources)
            if overlap and overlap.status != AGREE:
                issue = "conflicting_genotype_calls" if overlap.status == "conflicting_genotypes" else overlap.status
                return excluded(variant, issue)
    # Assess the union of compatible retained reference segments. The
    # order or granularity of compression must not determine the result.
    leading = [r for r in records if r["record_kind"] == RECORD_KIND_REFERENCE_BLOCK]
    if not leading:
        return None
    segments = sorted(leading + later, key=lambda r: (r["pos"], -r["end"]))
    explicit = {
        (r["offset"], r["sample_index"]) for r in span
        if (r["sample"] or {}).get("LEN") not in (None, "", ".")
    }
    for i, row in enumerate(records):
        if row["record_kind"] != RECORD_KIND_REFERENCE_BLOCK:
            continue
        # Only a supplied REF can resolve a multi-base target inside a
        # block. Its bases cannot fill a gap or overrule another observation.
        # An uncarried padded variant can retain only its anchor in the
        # interval index. Its explicit GT still addresses its exact REF.
        # Never extend coverage from this padding for a different target.
        covered = row["end"]
        if (row["pos"] == pos and len(row["ref"]) == end - pos + 1
                and (row["offset"], row["sample_index"]) not in explicit):
            covered = end
        support = []
        ref = str(variant.get("reference_allele") or "").upper()
        for other in segments:
            if other is row or other["sample_index"] != row["sample_index"]:
                continue
            if other["pos"] > covered + 1:
                break
            if other["record_kind"] != RECORD_KIND_REFERENCE_BLOCK:
                return missing(variant, "overlapping_variant", record=other)
            if not is_passing_call(other["filter"], other["sample"]):
                return excluded(variant, "filter_fail", record=other)
            if issue := _block_issue(other):
                return missing(variant, issue, record=other)
            if len(other["observed_alleles"]) != len(row["observed_alleles"]):
                return excluded(variant, "conflicting_genotype_calls")
            start = max(0, other["pos"] - pos)
            shared = other["ref"][max(0, pos - other["pos"]):end - other["pos"] + 1].upper()
            if ref and ref[start:start + len(shared)] != shared:
                return missing(variant, "reference_mismatch", record=other)
            if covered < end and other["end"] > covered:
                covered = other["end"]
                support.append(other)
        if covered < end:
            return missing(variant, "incomplete_reference_interval", record=row)
        if support:
            # Never alter the batch's shared row or lend evidence to another term.
            records[i] = {**row, "additional_reference_records": support}
    return None


def _block_issue(record: JsonObject) -> str | None:
    # A block minimum of zero leaves the particular uncovered base unknown.
    if record["depth"] == 0:
        return "zero_depth_reference_block"
    if record["genotype_quality"] == 0 and not record.get("reference_quality_basis"):
        return "unconfirmed_reference_block"
    return None


def _interior_base(
    record: JsonObject, position: int, bases: bytearray, effect: str, other: str,
) -> tuple[str, str]:
    """Only a reference-only, all-zero block and two literal SNV alleles qualify."""
    pos, end = record["pos"], record["end"]
    alleles = {effect, other}
    if (
        len(alleles) != 2 or not alleles <= {"A", "C", "G", "T"}
        or not alt_is_reference_only(record["alt"] or "")
        or called_indices(record["genotype"], record["alts"]) not in ([0], [0, 0])
        or not (1 <= pos < position <= end <= len(bases))
    ):
        return "", "unresolved_reference_base"
    if chr(bases[pos - 1]) != record["ref"].upper():
        return "", "reference_mismatch"
    base = chr(bases[position - 1])
    if base not in "ACGT":
        return "", "unresolved_reference_base"
    if base not in alleles:
        return "", "reference_mismatch"
    if record["depth"] is None or record["depth"] <= 0:
        return "", "zero_depth_reference_block" if record["depth"] == 0 else "unconfirmed_reference_block"
    if (record.get("genotype_quality") or 0) <= 0 and not record.get("reference_quality_basis"):
        return "", "unconfirmed_reference_block"
    return base, ""


def _dosage_from_record(
    record: JsonObject, variant: JsonObject, bases: bytearray | None = None,
) -> JsonObject:
    effect = str(variant["effect_allele"]).upper()
    other = str(variant.get("other_allele") or "").upper()
    if is_array_genotype_record(record):
        if not is_passing_filter(record.get("filter")):
            return excluded(variant, "filter_fail", record=record)
        allowed = [effect, other] if other else None
        array_dosage = count_array_allele(record, target_allele=effect, allowed_alleles=allowed)
        if array_dosage["status"] != "matched":
            reason = str(array_dosage.get("reason") or "unparseable_genotype")
            if reason == "array_genotype_allele_outside_allowed_alleles":
                reason = "genotype_allele_outside_score_alleles"
            elif reason == "array_allele_model_not_single_base":
                reason = "score_allele_model_not_supported_by_array_genotype"
            elif reason == "array_target_allele_not_single_base":
                reason = "effect_allele_not_supported_by_array_genotype"
            elif reason == "missing_genotype":
                reason = "no_call"
            return missing(variant, reason, record=record)
        return matched(
            variant,
            effect_allele_dosage=float(array_dosage["dosage"]),
            ploidy=int(array_dosage["ploidy"]),
            record=record,
            match_type="consumer_array_letter_count",
        )
    checked = _sequence_alleles(record, variant, bases, effect, other)
    if isinstance(checked, dict):
        return checked
    record, ref, alts, alleles = checked
    return _called_dosage(variant, record, alleles, {ref, *alts}, effect, other)


def _sequence_alleles(
    record: JsonObject, variant: JsonObject, bases: bytearray | None, effect: str, other: str,
) -> tuple[JsonObject, str, list[str], list[str]] | JsonObject:
    """Check each retained GT before assessing the combined score allele model."""
    genotype = str(record.get("genotype") or "")
    if not is_passing_filter(record.get("filter")):
        return excluded(variant, "filter_fail", record=record)
    if not is_passing_call(record["filter"], record["sample"]):
        return excluded(variant, "genotype_filter_fail", record=record)
    if not genotype or "." in genotype:
        return missing(variant, "missing_genotype", record=record)
    record_is_reference_block = record.get("record_kind") == RECORD_KIND_REFERENCE_BLOCK
    if not record_is_reference_block and record["depth"] == 0:
        return missing(variant, "zero_depth_variant_call", record=record)
    variant_ref = str(variant.get("reference_allele") or "").upper()
    ref = str(record.get("ref") or "").upper()
    if (record_is_reference_block and len(variant_ref) > 1 and bases is None
            and (record["pos"] < int(variant["pos"]) or len(ref) < len(variant_ref))):
        # The span check has verified coverage and any additional retained
        # records. A block's REF can be shorter than the requested sequence.
        offset = int(variant["pos"]) - int(record["pos"])
        if not variant_ref.startswith(ref[offset:offset + len(variant_ref)]):
            return missing(variant, "reference_mismatch", record=record)
        ref = variant_ref
        record = {**record, "reference_base": ref, "reference_base_source": "supplied_allele"}
    elif int(record["pos"]) != int(variant["pos"]):
        if not record_is_reference_block:
            return missing(variant, "unresolved_reference_base", record=record)
        if bases is not None:
            ref, issue = _interior_base(record, int(variant["pos"]), bases, effect, other)
            if issue or (variant_ref and variant_ref != ref):
                return missing(variant, issue or "reference_mismatch", record=record)
            # Never overwrite the record's own REF, or leak a resolved base to
            # a second score term that refers to another position in this block.
            record = {**record, "reference_base": ref, "reference_base_source": "verified_fasta"}
        elif variant_ref:
            # Compare shared literal bases before using the supplied sequence.
            # An END field extends the span but supplies no additional bases.
            offset = int(variant["pos"]) - int(record["pos"])
            shared = ref[offset:offset + len(variant_ref)]
            if not variant_ref.startswith(shared):
                return missing(variant, "reference_mismatch", record=record)
            ref = variant_ref
        else:
            return missing(variant, "unresolved_reference_base", record=record)
    elif bases is not None and bases[record["pos"] - 1:record["pos"] - 1 + len(ref)] != ref.encode():
        return missing(variant, "reference_mismatch", record=record)
    elif variant_ref and variant_ref != ref:
        return missing(variant, "reference_mismatch", record=record)
    alts = [str(value).upper() for value in record.get("alts") or []]
    if ref in alts or len(set(alts)) != len(alts):
        return missing(variant, "invalid_allele_declaration", record=record)
    indices = called_indices(genotype, alts)
    if not indices or (record_is_reference_block and any(indices)):
        return missing(variant, "unparseable_genotype", record=record)
    allele_bases = [ref if i == 0 else alts[i - 1] for i in indices]
    if any(not allele or allele.strip("ACGT") for allele in allele_bases):
        return missing(variant, "unresolved_called_allele", record=record)
    if record_is_reference_block:
        if issue := _block_issue(record):
            return missing(variant, issue, record=record)
    return record, ref, alts, allele_bases


def _called_dosage(
    variant: JsonObject, record: JsonObject, allele_bases: list[str] | tuple[str, ...],
    declared: set[str], effect: str, other: str,
) -> JsonObject:
    if record["record_kind"] == RECORD_KIND_REFERENCE_BLOCK and allele_bases[0] in {effect, other}:
        # A literal ALT constrains the model at its anchor even for 0/0.
        # Only a reference-only block can supply an undeclared counterpart.
        reference_only = record["pos"] != int(variant["pos"]) or (
            "additional_call_records" not in record and alt_is_reference_only(record["alt"])
        )
        # An anchor base shared by both sides of an indel does not establish
        # which sequence is REF. An explicit REF has already passed the span checks.
        if reference_only and other and not variant.get("reference_allele") and (
            len(effect) != len(other) or (effect + other).strip("ACGT")
        ):
            return missing(variant, "unresolved_reference_base", record=record)
        if reference_only or (effect in declared and (not other or other in declared)):
            return matched(
                variant,
                effect_allele_dosage=float(len(allele_bases) if effect == allele_bases[0] else 0),
                ploidy=len(allele_bases),
                record=record,
                match_type="reference_haploid_inferred" if len(allele_bases) == 1 else "reference_homozygous_inferred",
            )
    if other:
        if other not in declared:
            return missing(variant, "other_allele_not_in_record", record=record)
        score_alleles = {effect, other}
        if any(allele not in score_alleles for allele in allele_bases):
            return missing(variant, "genotype_allele_outside_score_alleles", record=record)
    if effect not in declared:
        return missing(variant, "effect_allele_not_in_record", record=record)
    dosage = float(sum(1 for allele in allele_bases if allele == effect))
    return matched(
        variant,
        effect_allele_dosage=dosage,
        ploidy=len(allele_bases),
        record=record,
        match_type="reconciled_allele_count" if "additional_call_records" in record else "direct_allele_count",
    )
