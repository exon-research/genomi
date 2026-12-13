"""Exact fixed-size call-loss scenarios on matched additive score loci."""

from __future__ import annotations

from decimal import Decimal
from math import comb, isfinite
from typing import Any

import numpy as np

from .coverage_gaps import conditional_histograms, gap_layout
from .locus_loss import attributed_rows, can_factor
from .window_loss import window_rows, window_plan


def valid_request(value: Any) -> bool:
    if type(value) is not dict or set(value) - {"gap_condition", "by_locus", "window_size"} != {"lost_counts", "thresholds"}:
        return False
    if "by_locus" in value and type(value["by_locus"]) is not bool:
        return False
    if "window_size" in value and (
        type(value["window_size"]) is not int
        or not 2 <= value["window_size"] <= 32
        or not value.get("by_locus")
        or "gap_condition" not in value
    ):
        return False
    if "gap_condition" in value:
        gap = value["gap_condition"]
        if (
            type(gap) is not dict
            or set(gap) != {"max_distance_bp", "count_change"}
            or type(gap["max_distance_bp"]) is not int
            or not 1 <= gap["max_distance_bp"] <= 10**9
            or type(gap["count_change"]) is not int
            or abs(gap["count_change"]) > 32
        ):
            return False
    counts, thresholds = value["lost_counts"], value["thresholds"]
    return (
        type(counts) is list
        and 1 <= len(counts) <= 16
        and all(type(n) is int and 1 <= n <= 32 for n in counts)
        and len(set(counts)) == len(counts)
        and type(thresholds) is list
        and 1 <= len(thresholds) <= 16
        and all(type(t) in (int, float) and 0 <= t <= 1e12 and isfinite(t) for t in thresholds)
        and len(set(thresholds)) == len(thresholds)
    )


def _outside(reason: str) -> dict[str, Any]:
    return {"status": "out_of_scope_for_input", "reason": reason}


def call_loss_distribution(
    matched: list[dict[str, Any]], request: dict[str, Any], *, unresolved: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Count subsets by score change. Each matched position may be lost at most once."""
    if not valid_request(request):
        return _outside("invalid_call_loss_parameters")
    n = len(matched)
    largest = max(request["lost_counts"])
    width = request.get("window_size", 1)
    if width > min(request["lost_counts"]):
        return _outside("window_exceeds_loss_count")
    if largest > n:
        return _outside("loss_count_exceeds_matched_loci")
    # All intermediate coefficients are bounded by their row totals. Keep counts
    # exactly representable for hosts decoding JSON integers as binary64.
    if n > 10000 or comb(n, min(n // 2, largest)) > 2**53 - 1:
        return _outside("exact_subset_count_limit")
    if len({(r["chrom"], r["pos"]) for r in matched}) != n:
        return _outside("multiple_terms_per_matched_locus")
    condition = request.get("gap_condition")
    if condition:
        if unresolved is None or any(t.get("liftover_reason") for t in unresolved):
            return _outside("incomplete_score_coordinates")
        if len(unresolved) + n > 10000:
            return _outside("gap_layout_size_limit")
        matched = sorted(matched, key=lambda t: (t["chrom"], t["pos"]))
    # Removing a contribution changes the score by its negative. Preserve the
    # imported decimal weights through multiplication and inclusive comparisons.
    deltas = [-Decimal(str(r["effect_weight"])) * int(r["effect_allele_dosage"]) for r in matched]
    if any(not d.is_finite() or abs(d) > 1e12 for d in deltas):
        return _outside("unsupported_effect_weight")
    digits = max(0, max(-d.as_tuple().exponent for d in deltas))
    if digits > 12:
        return _outside("exact_weight_precision_limit")
    scale = 10**digits
    changes = [int(d * scale) for d in deltas]
    minimum = min(changes)
    span = max(changes) - minimum
    cells = largest + 1 + span * largest * (largest + 1) // 2
    if cells > 2_000_000 or cells * n > 200_000_000:
        return _outside("exact_distribution_size_limit")

    evidence = {}
    if condition:
        bins = sum((2 * k + 1) * (k * span + 1) for k in range(largest + 1))
        if bins > 9_000_000 or bins * n > 1_200_000_000:
            return _outside("exact_gap_distribution_size_limit")
        layout = gap_layout(matched, unresolved, condition["max_distance_bp"])
        if layout is None:
            return _outside("multiple_terms_per_score_locus")
        evidence["gap_condition"] = {
            **condition,
            "initial_gaps": layout.initial_gaps,
            "unresolved_loci": layout.unresolved_loci,
        }
        hist = conditional_histograms(changes, largest, layout.effects)
    else:
        hist = _uniform_histograms(changes, largest, span, minimum)
    factor = False
    if width > 1:
        plan = window_plan([site["chrom"] for site in matched], layout.effects, width, largest, span)
        if plan is None or len(plan) * len(request["lost_counts"]) * len(request["thresholds"]) > 2000:
            return _outside("window_distribution_size_limit")
        if not plan:
            return _outside("no_complete_chromosome_window")
        evidence["window_size"] = width
    elif request.get("by_locus"):
        factor = bool(condition) and can_factor(layout.effects, largest, span)
        work = sum((2 * k + 1 if condition else 1) * (k * span + 1) for k in range(largest))
        if (
            (not factor and n * n * work > 14_000_000_000)
            or n * len(request["lost_counts"]) * len(request["thresholds"]) > 2000
        ):
            return _outside("locus_distribution_size_limit")

    scenarios = []
    change = condition["count_change"] if condition else None
    for k in request["lost_counts"]:
        if int(hist[k].sum()) != comb(n, k):
            raise ArithmeticError("Inconsistent subset count")
        row = _select(hist, k, change)
        scenarios.append({"lost_count": k, **_summarize(row, k * minimum, scale, request["thresholds"])})
    if width > 1:
        by_count = {s["lost_count"]: s for s in scenarios}
        for start, k, row in window_rows(hist, changes, layout.effects, change, request["lost_counts"], plan):
            site = matched[start]
            key = f"{site['chrom']}:{site['pos']}"
            by_count[k].setdefault("by_locus", {})[key] = {
                "positions": [t["pos"] for t in matched[start:start + width]],
                **_summarize(row, k * minimum, scale, request["thresholds"]),
            }
    elif request.get("by_locus"):
        if factor:
            by_count = {s["lost_count"]: s for s in scenarios}
            for i, k, row in attributed_rows(hist, changes, layout.effects, change, request["lost_counts"]):
                site = matched[i]
                key = f"{site['chrom']}:{site['pos']}"
                by_count[k].setdefault("by_locus", {})[key] = _summarize(row, k * minimum, scale, request["thresholds"])
        else:
            _attribute_losses(scenarios, matched, unresolved, changes, request, scale, evidence)
        for scenario in scenarios:
            _check_attribution(scenario)
    return {
        "status": "completed",
        "method": "uniform_loss_without_replacement",
        **evidence,
        "quantity": "raw_score_after_loss_minus_observed",
        "tails": "strictly_below_negative_threshold_and_above_positive_threshold",
        "matched_loci": n,
        "scenarios": scenarios,
    }


def _uniform_histograms(changes: list[int], largest: int, span: int, minimum: int) -> list[np.ndarray]:
    hist = [np.zeros(k * span + 1, dtype=np.int64) for k in range(largest + 1)]
    hist[0][0] = 1
    for i, change in enumerate(changes, 1):
        offset = change - minimum
        for k in range(min(i, largest), 0, -1):
            prev = hist[k - 1]
            hist[k][offset : offset + len(prev)] += prev

    return hist


def _select(hist: list[np.ndarray], k: int, count_change: int | None) -> np.ndarray:
    if count_change is None:
        return hist[k]
    if abs(count_change) > k:
        return np.zeros(0, dtype=np.int64)
    return hist[k][k + count_change]


def _summarize(row: np.ndarray, base: int, scale: int, thresholds: list[float]) -> dict[str, Any]:
    total = int(row.sum())
    if not total:
        return {"subsets": 0, "status": "no_eligible_subsets"}
    tails = []
    for threshold in thresholds:
        limit = int(Decimal(str(threshold)) * scale)
        # Bin j represents signed change (j + base) / scale.
        first = max(0, -limit - base)
        last = max(0, limit - base + 1)
        tails.append({"threshold": threshold, "below": int(row[:first].sum()), "above": int(row[last:].sum())})
    return {"subsets": total, "tails": tails}


def _attribute_losses(
    scenarios: list[dict[str, Any]],
    matched: list[dict[str, Any]],
    unresolved: list[dict[str, Any]] | None,
    changes: list[int],
    request: dict[str, Any],
    scale: int,
    evidence: dict[str, Any],
) -> None:
    """Fix one lost locus. Draw the other k-1 relative to that new gap layout."""
    largest = max(request["lost_counts"]) - 1
    condition = request.get("gap_condition")
    for i, site in enumerate(matched):
        rest = changes[:i] + changes[i + 1 :]
        minimum = min(rest, default=0)
        shift = None
        if condition:
            assert unresolved is not None
            layout = gap_layout(matched[:i] + matched[i + 1 :], [*unresolved, site], condition["max_distance_bp"])
            assert layout is not None
            shift = condition["count_change"] + evidence["gap_condition"]["initial_gaps"] - layout.initial_gaps
            hist = conditional_histograms(rest, largest, layout.effects)
        else:
            hist = _uniform_histograms(rest, largest, max(rest, default=0) - minimum, minimum)
        for scenario in scenarios:
            k = scenario["lost_count"] - 1
            row = _select(hist, k, shift)
            result = _summarize(row, changes[i] + k * minimum, scale, request["thresholds"])
            key = f"{site['chrom']}:{site['pos']}"
            scenario.setdefault("by_locus", {})[key] = result


def _check_attribution(scenario: dict[str, Any]) -> None:
    k = scenario["lost_count"]
    rows = scenario["by_locus"].values()
    if sum(r["subsets"] for r in rows) != scenario["subsets"] * k:
        raise ArithmeticError("Inconsistent attributed subset count")
    for index, tail in enumerate(scenario.get("tails", [])):
        for side in ("below", "above"):
            if sum(r["tails"][index][side] for r in rows if r["subsets"]) != tail[side] * k:
                raise ArithmeticError("Inconsistent attributed tail count")
