"""Evidence for individual additive score terms and whole-score coverage."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from heapq import merge, nsmallest
from itertools import chain, groupby, islice
from math import fsum, isfinite
from operator import itemgetter
from typing import Any

JsonObject = dict[str, Any]
_AUTOSOMES = frozenset(str(i) for i in range(1, 23))


def source_term_count(imported: int, skipped: dict[str, int], metadata: JsonObject) -> int:
    """Count all score rows, even when no usable variant could be imported."""
    if not isinstance(skipped, dict) or any(type(n) is not int or n < 0 for n in skipped.values()):
        raise ValueError("Invalid skipped scoring file counts.")
    count = imported + sum(skipped.values())
    if "variants_number" in metadata:
        declared = str(metadata["variants_number"]).strip()
        if not declared.isdecimal() or int(declared) != count:
            raise ValueError(f"Scoring file declares variants_number={declared!r} but contains {count} rows.")
    return count


def distinct_matched_positions(matched: list[JsonObject]) -> int:
    """Count sample-build coordinates after liftover, without changing any score rows."""
    # Sort references to the existing integers per chromosome. Large scores
    # need neither a tuple and hash table entry per site nor a copy of each row.
    positions: dict[str, list[int]] = defaultdict(list)
    for term in matched:
        chrom = term["chrom"].removeprefix("chr")
        positions["MT" if chrom == "M" else chrom].append(term["pos"])
    count = 0
    for values in positions.values():
        values.sort()
        count += sum(1 for _ in groupby(values))
    return count


def weight_coverage(
    qc: JsonObject,
    manifest: JsonObject,
    matched: list[JsonObject],
    missing: list[JsonObject],
    excluded: list[JsonObject],
) -> JsonObject:
    """Measure represented coefficient mass, including observed dosage zero."""
    if manifest.get("skipped"):
        return {"status": "incomplete_scoring_file", "skipped": manifest["skipped"]}
    if not qc["accounting_complete"]:
        return {"status": "incomplete_variant_accounting"}
    observed = fsum(abs(t["effect_weight"]) for t in matched)
    # Sum the complete denominator once. Adding two rounded subtotals can
    # silently produce infinity and turn a positive coverage fraction into zero.
    total = fsum(abs(t["effect_weight"]) for t in chain(matched, missing, excluded))
    if not total:
        return {"status": "zero_total_absolute_weight"}
    return {
        "status": "completed",
        "matched": observed,
        "total": total,
        "fraction": observed / total,
    }


def contribution_sum(matched: list[JsonObject]) -> float:
    """Sum finite contributions, allowing cancellation after a large partial sum."""
    try:
        return fsum(term["contribution"] for term in matched)
    except OverflowError:
        # fsum can overflow before it reaches a cancelling term. Only on
        # that path, sum the binary floats exactly and round the final result.
        from fractions import Fraction

        return float(sum(Fraction(term["contribution"]) for term in matched))


def unresolved_bounds(context: JsonObject) -> JsonObject:
    """Bound only the unobserved part of a diploid autosomal sum, without imputation."""
    coverage = context["sample_qc"]["absolute_weight_coverage"]
    if coverage["status"] in {
        "incomplete_scoring_file",
        "incomplete_variant_accounting",
    }:
        return {"status": coverage["status"]}
    missing = context["missing_variants"]
    excluded = context["excluded_variants"]
    for term in chain(context["matched_variants"], missing, excluded):
        if term.get("liftover_reason"):
            return {"status": "unmapped_score_terms"}
        if str(term["chrom"]) not in _AUTOSOMES or term.get("ploidy", 2) != 2:
            return {"status": "outside_diploid_autosomal_scope"}
    minimum = 2 * fsum(t["effect_weight"] for t in chain(missing, excluded) if t["effect_weight"] < 0)
    maximum = 2 * fsum(t["effect_weight"] for t in chain(missing, excluded) if t["effect_weight"] > 0)
    if not isfinite(minimum) or not isfinite(maximum):
        return {"status": "score_arithmetic_overflow"}
    return {
        "status": "completed",
        "method": "independent_diploid_additive_terms",
        "minimum": minimum,
        "maximum": maximum,
    }


def _term_row(term: JsonObject, context: JsonObject) -> JsonObject:
    # One file row per term. Multiple weights can share a coordinate or rsID.
    index = term["variant_index"]
    original = context["score_variants"][index]
    row = {
        k: term[k]
        for k in (
            "status",
            "variant_id",
            "rsid",
            "chrom",
            "pos",
            "effect_allele",
            "other_allele",
            "effect_weight",
            "effect_allele_dosage",
            "ploidy",
            "match_type",
            "contribution",
            "reason",
        )
        if term.get(k) is not None
    }
    row["source_row_number"] = original["source_row_number"]
    if term.get("record"):
        row["sample_record"] = term["record"]
    qc = context["sample_qc"]
    if qc["score_genome_build"] != qc["genome_build"]:
        # Dropped terms retain score coordinates. Never label them with the sample build.
        row["genome_build"] = (
            qc["score_genome_build"]
            if term.get("liftover_reason")
            else qc["genome_build"]
        )
    return row


def term_page(
    context: JsonObject, *, term_status: str, order_by: str, offset: int, limit: int
) -> JsonObject:
    groups = _groups(context, term_status)
    total = sum(len(rows) for rows in groups.values())
    end = min(total, offset + limit)
    page = {
        "term_status": term_status,
        "order_by": order_by,
        "offset": offset,
        "total": total,
        "coverage_state": "data_returned" if offset < total else "in_scope_empty",
        "rows": [],
    }
    if offset < total:
        ordered = _ordered(context, groups, order_by, end)
        page["rows"] = [_term_row(t, context) for t in islice(ordered, offset, end)]
        if end < total:
            page["next_offset"] = end
    return page


def term_rows(context: JsonObject, *, term_status: str, order_by: str) -> Iterator[JsonObject]:
    """Stream the same ordered selection as an interactive review in one pass."""
    groups = _groups(context, term_status)
    total = sum(len(rows) for rows in groups.values())
    for term in _ordered(context, groups, order_by, total):
        yield _term_row(term, context)


def _groups(context: JsonObject, term_status: str) -> dict[str, list[JsonObject]]:
    groups = {
        "matched": context["matched_variants"],
        "missing": context["missing_variants"],
        "excluded": context["excluded_variants"],
    }
    if term_status == "unresolved":
        del groups["matched"]
    elif term_status != "all":
        groups = {term_status: groups[term_status]}
    return groups


def _ordered(
    context: JsonObject, groups: dict[str, list[JsonObject]], order_by: str, end: int,
) -> Iterator[JsonObject]:
    if order_by == "score_file":
        # Dosages keep score order. Dropped liftover terms precede any AGI exclusions.
        index = itemgetter("variant_index")
        if "excluded" in groups and context["sample_qc"].get("liftover"):
            groups["excluded"] = sorted(groups["excluded"], key=index)
        return merge(*groups.values(), key=index)
    field = "contribution" if order_by == "absolute_contribution" else "effect_weight"
    terms = chain.from_iterable(groups.values())

    def priority(term: JsonObject) -> tuple[float, int]:
        return -abs(term[field]), term["variant_index"]

    if end >= sum(len(rows) for rows in groups.values()):
        return iter(sorted(terms, key=priority))
    return iter(nsmallest(end, terms, key=priority))


def liftover_exclusions(
    dropped: list[JsonObject],
    *,
    source_build: str,
    target_build: str,
) -> list[JsonObject]:
    excluded: list[JsonObject] = []
    for variant in dropped:
        liftover_reason = str(variant.get("liftover_reason") or "unknown")
        excluded.append(
            {
                "status": "excluded",
                "reason": f"liftover_{liftover_reason}",
                "liftover_reason": liftover_reason,
                "liftover_source_build": source_build,
                "liftover_target_build": target_build,
                "variant_index": variant.get("variant_index"),
                "variant_id": variant.get("variant_id"),
                "rsid": variant.get("rsid"),
                "chrom": variant.get("chrom"),
                "pos": variant.get("pos"),
                "effect_allele": variant.get("effect_allele"),
                "other_allele": variant.get("other_allele"),
                "effect_weight": variant.get("effect_weight"),
            }
        )
    return excluded
