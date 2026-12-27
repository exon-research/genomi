from __future__ import annotations

from collections import defaultdict
import json
import sqlite3
from typing import Any

from ..coordinates import chromosome_aliases, chromosome_key
from .agi_bounds import evidence_exclusion, read_agi_bounds
from .array_genotypes import array_genotype_bases, count_array_allele, is_array_genotype_record
from .coordinate_build import ContigBounds
from .event_masks import CONFLICT, EventMasks
from .intervals import panel_span_join
from .filtering import is_passing_call, is_passing_filter
from .observations import called_indices
from .reference_quality import BlockPolicy, block_policy, mark_reference_quality
from .primary_reference import PrimaryReference
from .vcf import alt_is_reference_only, parse_sample
from .record_kinds import (
    RECORD_KIND_ARRAY_NO_CALL,
    RECORD_KIND_NO_CALL,
    RECORD_KIND_REFERENCE_BLOCK,
    RECORD_KIND_VARIANT_CALL,
)

JsonObject = dict[str, Any]

_MINIMAL_COLUMNS = (
    "r.chrom, r.pos, r.end, r.ref, r.alt, r.filter, r.format, r.genotype, r.depth, "
    "r.record_kind, r.observed_alleles, r.offset, r.sample_index, r.chrom_sort, "
    "r.genotype_quality, case when instr(r.format, 'FT') or (:blocks and r.genotype_quality = 0) "
    "then r.sample end as filtered_sample"
)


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
    results: list[JsonObject] = [{}] * len(variants)

    def resolve(indices: list[int] | range, bases: bytearray | None) -> None:
        for start in range(0, len(indices), 32768):
            group = indices[start:start + 32768]
            batch = _batch(
                connection, [variants[i] for i in group], masks, bounds,
                skip_ambiguous_palindromic, bases,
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
    skip_ambiguous_palindromic: bool, bases: bytearray | None,
) -> list[JsonObject]:
    results: list[JsonObject | None] = [None] * len(variants)
    candidates_per_variant: list[list[str]] = []
    sites: list[tuple[str, int]] = []
    sites_seen: set[tuple[str, int]] = set()

    for i, variant in enumerate(variants):
        if skip_ambiguous_palindromic and variant.get("palindromic") and not variant.get("harmonized"):
            results[i] = _excluded(variant, "ambiguous_palindromic_unharmonized")
            candidates_per_variant.append([])
            continue
        other = variant.get("other_allele")
        if other and str(other).upper() == str(variant["effect_allele"]).upper():
            results[i] = _excluded(variant, "identical_score_alleles")
            candidates_per_variant.append([])
            continue
        candidates = chromosome_aliases(str(variant["chrom"]))
        candidates_per_variant.append(candidates)
        pos = int(variant["pos"])
        for candidate in candidates:
            key = (candidate, pos)
            if key in sites_seen:
                continue
            sites_seen.add(key)
            sites.append(key)

    if not sites:
        for i, variant in enumerate(variants):
            if results[i] is None:
                results[i] = _missing(variant, "no_record_at_locus")
        return [item for item in results if item is not None]

    records_by_key = _bulk_fetch_records(connection, sites)

    for i, variant in enumerate(variants):
        if results[i] is not None:
            continue
        pos = int(variant["pos"])
        seen_records: set[tuple[int, int]] = set()
        candidate_records: list[JsonObject] = []
        for candidate in candidates_per_variant[i]:
            for record in records_by_key.get((candidate, pos), ()):
                dedupe = (int(record["offset"]), int(record["sample_index"]))
                if dedupe in seen_records:
                    continue
                seen_records.add(dedupe)
                candidate_records.append(record)
        end = pos + max(1, len(variant.get("reference_allele") or "")) - 1
        if reason := evidence_exclusion(bounds, str(variant["chrom"]), pos, end, candidate_records):
            results[i] = _excluded(variant, reason, record=candidate_records[0] if len(candidate_records) == 1 else None)
            continue
        mask = masks.reason(str(variant["chrom"]), pos, end)
        if mask:
            no_call = next((r for r in candidate_records if r["record_kind"] in (
                RECORD_KIND_NO_CALL, RECORD_KIND_ARRAY_NO_CALL
            )), None)
            if no_call:
                results[i] = _missing(variant, "no_call", record=no_call)
                continue
            if mask == CONFLICT:
                results[i] = _excluded(variant, mask)
                continue
            alleles = {str(variant.get(k) or "").upper() for k in ("effect_allele", "other_allele")}
            if not any(
                r["record_kind"] == RECORD_KIND_VARIANT_CALL and r["pos"] == pos and
                any(base != r["ref"] and base in alleles for base in r["observed_alleles"])
                for r in candidate_records
            ):
                results[i] = _missing(variant, mask)
                continue
        if not candidate_records:
            results[i] = _missing(variant, "no_record_at_locus")
            continue
        results[i] = _resolve_dosage(candidate_records, variant, bases)

    return [item for item in results if item is not None]


def _identity(record: JsonObject, variant: JsonObject) -> tuple[str, list[str]]:
    """Compare called alleles across overlapping records, independent of GT order."""
    if is_array_genotype_record(record):
        return "", sorted(array_genotype_bases(record) or [])
    if record["pos"] != int(variant["pos"]):
        ref = str(record.get("reference_base") or variant["reference_allele"]).upper()
        return ref, [ref] * len(called_indices(record["genotype"], []))
    ref = record["ref"].upper()
    alts = [allele.upper() for allele in record["alts"]]
    indices = called_indices(record["genotype"], alts)
    return ref, sorted(ref if i == 0 else alts[i - 1] for i in indices)


def _resolve_dosage(records: list[JsonObject], variant: JsonObject, bases: bytearray | None) -> JsonObject:
    """Use concordant calls only. A span is never a second point genotype."""
    match = None
    gap = None
    reference = ""
    observed = None
    for record in records:
        kind = record["record_kind"]
        if kind in (RECORD_KIND_NO_CALL, RECORD_KIND_ARRAY_NO_CALL):
            return _missing(variant, "no_call", record=record)
        if record["pos"] != int(variant["pos"]) and kind != RECORD_KIND_REFERENCE_BLOCK:
            return _missing(variant, "overlapping_variant", record=record)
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
                return _excluded(variant, "conflicting_genotype_calls")
            reference = ref or reference
            observed = alleles
        if match is None:
            match = resolved
    if match and gap:
        # A point call cannot verify the reference base of another record.
        # Preserve that uncertainty until both calls can be compared.
        if gap["reason"] in {"unresolved_reference_base", "unconfirmed_reference_block", "zero_depth_reference_block"}:
            return gap
        return _excluded(variant, "conflicting_genotype_calls")
    return match or gap or _missing(variant, "alleles_not_observed_at_locus")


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


def _bulk_fetch_records(
    connection: sqlite3.Connection,
    sites: list[tuple[str, int]],
) -> dict[tuple[str, int], list[JsonObject]]:
    connection.execute("drop table if exists _agi_dosage_sites")
    connection.execute("create temp table _agi_dosage_sites (chrom text not null, pos integer not null)")
    try:
        connection.executemany("insert into _agi_dosage_sites(chrom, pos) values (?, ?)", sites)

        records_by_key: dict[tuple[str, int], list[JsonObject]] = {}
        seen_keys: set[tuple[str, int, int, int]] = set()

        # Drive exact seeks from the panel. SQLite otherwise scans the whole
        # callset to probe the temporary index even for a handful of sites.
        blocks = block_policy(connection)
        point_rows = connection.execute(
            f"""
            select {_MINIMAL_COLUMNS}
            from _agi_dosage_sites s
            cross join records r on r.chrom = s.chrom and r.pos = s.pos
            order by r.chrom_sort, r.pos, r.offset, r.sample_index
            """, {"blocks": blocks.enabled},
        )
        for row in point_rows:
            chrom = str(row["chrom"])
            pos = int(row["pos"])
            offset = int(row["offset"])
            sample_index = int(row["sample_index"] or 0)
            dedupe_key = (chrom, pos, offset, sample_index)
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)
            records_by_key.setdefault((chrom, pos), []).append(_row_to_record_dict(row, blocks))

        # Interior deletions and no-calls both mask reference inference.
        span_rows = connection.execute(
            f"""
            select s.chrom as query_chrom, s.pos as query_pos, {_MINIMAL_COLUMNS}
            {panel_span_join(connection, "_agi_dosage_sites", len(sites))}
            order by r.pos desc, r.offset, r.sample_index
            """, {"blocks": blocks.enabled},
        )
        for row in span_rows:
            query_chrom = str(row["query_chrom"])
            query_pos = int(row["query_pos"])
            offset = int(row["offset"])
            sample_index = int(row["sample_index"] or 0)
            dedupe_key = (query_chrom, query_pos, offset, sample_index)
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)
            records_by_key.setdefault((query_chrom, query_pos), []).append(_row_to_record_dict(row, blocks))

        return records_by_key
    finally:
        connection.execute("drop table if exists _agi_dosage_sites")


def _row_to_record_dict(row: sqlite3.Row, sequencing_blocks: BlockPolicy) -> JsonObject:
    alt = "" if row["alt"] == "." else str(row["alt"] or "")
    record = {
        "chrom": row["chrom"],
        "pos": int(row["pos"]),
        "end": int(row["end"]),
        "ref": row["ref"],
        "alt": alt,
        "alts": alt.split(",") if alt else [],
        "filter": row["filter"],
        "sample": parse_sample(row["format"], row["filtered_sample"]) if row["filtered_sample"] else None,
        "format": row["format"],
        "genotype": row["genotype"],
        "depth": row["depth"],
        "genotype_quality": row["genotype_quality"],
        "record_kind": row["record_kind"],
        "observed_alleles": _json_list(row["observed_alleles"]),
        "offset": int(row["offset"]),
        "sample_index": int(row["sample_index"] or 0),
    }
    if sequencing_blocks.applies(row["offset"]) and record["record_kind"] == RECORD_KIND_REFERENCE_BLOCK and record["genotype_quality"] == 0:
        mark_reference_quality(record)
    return record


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
    genotype = str(record.get("genotype") or "")
    if is_array_genotype_record(record):
        if record.get("record_kind") == RECORD_KIND_ARRAY_NO_CALL:
            return _missing(variant, "no_call", record=record)
        if not is_passing_filter(record.get("filter")):
            return _excluded(variant, "filter_fail", record=record)
        effect = str(variant["effect_allele"]).upper()
        other = str(variant.get("other_allele") or "").upper()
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
            return _missing(variant, reason, record=record)
        return _matched(
            variant,
            effect_allele_dosage=float(array_dosage["dosage"]),
            ploidy=int(array_dosage["ploidy"]),
            record=record,
            match_type="consumer_array_letter_count",
        )
    if not is_passing_filter(record.get("filter")):
        return _excluded(variant, "filter_fail", record=record)
    if not is_passing_call(record["filter"], record["sample"]):
        return _excluded(variant, "genotype_filter_fail", record=record)
    if not genotype or "." in genotype:
        return _missing(variant, "missing_genotype", record=record)
    effect = str(variant["effect_allele"]).upper()
    other = str(variant.get("other_allele") or "").upper()
    record_is_reference_block = record.get("record_kind") == RECORD_KIND_REFERENCE_BLOCK
    if not record_is_reference_block and record["depth"] == 0:
        return _missing(variant, "zero_depth_variant_call", record=record)
    variant_ref = str(variant.get("reference_allele") or "").upper()
    ref = str(record.get("ref") or "").upper()
    if int(record["pos"]) != int(variant["pos"]):
        if not record_is_reference_block:
            return _missing(variant, "unresolved_reference_base", record=record)
        if bases is not None:
            ref, issue = _interior_base(record, int(variant["pos"]), bases, effect, other)
            if issue or (variant_ref and variant_ref != ref):
                return _missing(variant, issue or "reference_mismatch", record=record)
            # Never overwrite the record's own REF, or leak a resolved base to
            # a second score term that refers to another position in this block.
            record = {**record, "reference_base": ref, "reference_base_source": "verified_fasta"}
        elif variant_ref:
            ref = variant_ref
        else:
            return _missing(variant, "unresolved_reference_base", record=record)
    elif bases is not None and bases[record["pos"] - 1:record["pos"] - 1 + len(ref)] != ref.encode():
        return _missing(variant, "reference_mismatch", record=record)
    elif variant_ref and variant_ref != ref:
        return _missing(variant, "reference_mismatch", record=record)
    alts = [str(value).upper() for value in record.get("alts") or []]
    indices = called_indices(genotype, alts)
    if not indices:
        return _missing(variant, "unparseable_genotype", record=record)
    allele_bases = [ref if i == 0 else alts[i - 1] for i in indices]
    if record_is_reference_block and not any(indices):
        # A block minimum of zero leaves the particular uncovered base unknown.
        if record["depth"] == 0:
            return _missing(variant, "zero_depth_reference_block", record=record)
        if record.get("genotype_quality") == 0 and not record.get("reference_quality_basis"):
            return _missing(variant, "unconfirmed_reference_block", record=record)
        if ref in {effect, other}:
            return _matched(
                variant,
                effect_allele_dosage=float(len(indices) if effect == ref else 0),
                ploidy=len(indices),
                record=record,
                match_type="reference_haploid_inferred" if len(indices) == 1 else "reference_homozygous_inferred",
            )
    effect_in_record = effect in {ref, *alts}
    other_in_record = other and other in {ref, *alts}
    if other:
        if not other_in_record:
            return _missing(variant, "other_allele_not_in_record", record=record)
        score_alleles = {effect, other}
        if any(allele not in score_alleles for allele in allele_bases):
            return _missing(variant, "genotype_allele_outside_score_alleles", record=record)
    elif not effect_in_record:
        return _missing(variant, "effect_allele_not_in_record", record=record)
    dosage = float(sum(1 for allele in allele_bases if allele == effect))
    return _matched(
        variant,
        effect_allele_dosage=dosage,
        ploidy=len(allele_bases),
        record=record,
        match_type="direct_allele_count",
    )


def _sample_record(record: JsonObject) -> JsonObject:
    """Project the indexed call used for this decision, never unrelated FORMAT fields."""
    evidence = {
        key: record[key] for key in (
            "chrom", "pos", "end", "ref", "alt", "genotype", "record_kind",
            "filter", "depth", "genotype_quality", "observed_alleles", "reference_quality_basis",
            "sample_index", "reference_base", "reference_base_source",
        ) if record.get(key) not in (None, "", [])
    }
    if ft := (record.get("sample") or {}).get("FT"):
        evidence["sample_filter"] = ft
    if record.get("offset") is not None:
        evidence["record_offset"] = record["offset"]
    return evidence


def _matched(
    variant: JsonObject,
    *,
    effect_allele_dosage: float,
    ploidy: int,
    record: JsonObject,
    match_type: str,
) -> JsonObject:
    return {
        "status": "matched",
        "variant_index": variant["variant_index"],
        "variant_id": variant.get("variant_id"),
        "rsid": variant.get("rsid"),
        "chrom": variant["chrom"],
        "pos": variant["pos"],
        "effect_allele": str(variant["effect_allele"]).upper(),
        "other_allele": str(variant.get("other_allele") or "").upper() or None,
        "effect_weight": float(variant["effect_weight"]),
        "effect_allele_dosage": effect_allele_dosage,
        "ploidy": ploidy,
        "contribution": effect_allele_dosage * float(variant["effect_weight"]),
        "record": _sample_record(record),
        "match_type": match_type,
    }


def _missing(variant: JsonObject, reason: str, *, record: JsonObject | None = None) -> JsonObject:
    return _nonmatch("missing", variant, reason, record=record)


def _excluded(variant: JsonObject, reason: str, *, record: JsonObject | None = None) -> JsonObject:
    return _nonmatch("excluded", variant, reason, record=record)


def _nonmatch(status: str, variant: JsonObject, reason: str, *, record: JsonObject | None = None) -> JsonObject:
    payload: JsonObject = {
        "status": status,
        "reason": reason,
        "variant_index": variant["variant_index"],
        "variant_id": variant.get("variant_id"),
        "rsid": variant.get("rsid"),
        "chrom": variant["chrom"],
        "pos": variant["pos"],
        "effect_allele": variant["effect_allele"],
        "other_allele": variant.get("other_allele"),
        "effect_weight": float(variant["effect_weight"]),
    }
    if record:
        payload["record"] = _sample_record(record)
    return payload


def _json_list(value: Any) -> list[str]:
    if not value:
        return []
    try:
        parsed = json.loads(str(value))
    except (TypeError, json.JSONDecodeError):
        return []
    return [str(item) for item in parsed] if isinstance(parsed, list) else []
