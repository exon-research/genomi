"""Exact fixed-size call-loss scenarios on matched additive score loci."""

from __future__ import annotations

from decimal import Decimal
from math import comb, isfinite
from typing import Any

import numpy as np


def valid_request(value: Any) -> bool:
    if type(value) is not dict or set(value) != {"lost_counts", "thresholds"}:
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


def call_loss_distribution(matched: list[dict[str, Any]], request: dict[str, Any]) -> dict[str, Any]:
    """Count subsets by score change. Each matched position may be lost at most once."""
    if not valid_request(request):
        return _outside("invalid_call_loss_parameters")
    n = len(matched)
    largest = max(request["lost_counts"])
    if largest > n:
        return _outside("loss_count_exceeds_matched_loci")
    # All intermediate coefficients are bounded by their row totals. Keep counts
    # exactly representable for hosts decoding JSON integers as binary64.
    if n > 10000 or comb(n, min(n // 2, largest)) > 2**53 - 1:
        return _outside("exact_subset_count_limit")
    if len({(r["chrom"], r["pos"]) for r in matched}) != n:
        return _outside("multiple_terms_per_matched_locus")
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

    hist = [np.zeros(k * span + 1, dtype=np.int64) for k in range(largest + 1)]
    hist[0][0] = 1
    for i, change in enumerate(changes, 1):
        offset = change - minimum
        for k in range(min(i, largest), 0, -1):
            prev = hist[k - 1]
            hist[k][offset : offset + len(prev)] += prev

    scenarios = []
    for k in request["lost_counts"]:
        row = hist[k]
        total = comb(n, k)
        if int(row.sum()) != total:
            raise ArithmeticError("Inconsistent subset count")
        tails = []
        for threshold in request["thresholds"]:
            limit = int(Decimal(str(threshold)) * scale)
            # Bin j represents signed change (j + k*minimum) / scale.
            first = max(0, -limit - k * minimum)
            last = max(0, limit - k * minimum + 1)
            tails.append({"threshold": threshold, "below": int(row[:first].sum()), "above": int(row[last:].sum())})
        scenarios.append({"lost_count": k, "subsets": total, "tails": tails})
    return {
        "status": "completed",
        "method": "uniform_loss_without_replacement",
        "quantity": "raw_score_after_loss_minus_observed",
        "tails": "strictly_below_negative_threshold_and_above_positive_threshold",
        "matched_loci": n,
        "scenarios": scenarios,
    }
