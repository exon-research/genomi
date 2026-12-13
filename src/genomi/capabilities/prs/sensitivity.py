"""Sensitivity of a partial additive score to unresolved autosomal terms."""

from __future__ import annotations

from collections import defaultdict
from itertools import chain
from math import fsum, isfinite
from typing import Any

_AUTOSOMES = frozenset(str(i) for i in range(1, 23))


def dosage_sensitivity(context: dict[str, Any]) -> dict[str, Any]:
    """Keep measured weight separate from independent diploid dosage scenarios."""
    skipped = context["score_manifest"].get("skipped")
    if skipped:
        return {"status": "incomplete_scoring_file", "skipped": skipped}
    if not context["sample_qc"]["accounting_complete"]:
        return {"status": "incomplete_variant_accounting"}
    groups = defaultdict(list)
    for term in chain(context["matched_variants"], context["missing_variants"], context["excluded_variants"]):
        if term.get("liftover_reason"):
            return {"status": "unmapped_score_terms"}
        if str(term["chrom"]) not in _AUTOSOMES or term.get("ploidy", 2) != 2:
            return {"status": "outside_diploid_autosomal_scope"}
        if not isfinite(term["effect_weight"]):
            return {"status": "invalid_effect_weight"}
        groups[int(term["chrom"])].append(term)

    rows = []
    for chrom, terms in sorted(groups.items()):
        resolved = [t["contribution"] for t in terms if t["status"] == "matched"]
        unknown = [t["effect_weight"] for t in terms if t["status"] != "matched"]
        rows.append(
            {
                "chrom": str(chrom),
                "matched_count": len(resolved),
                "unresolved_count": len(unknown),
                "observed_contribution": fsum(resolved),
                "unresolved_min": 2 * fsum(w for w in unknown if w < 0),
                "unresolved_max": 2 * fsum(w for w in unknown if w > 0),
            }
        )
    return {
        "status": "completed",
        "method": "independent_diploid_additive_terms",
        "by_chromosome": rows,
    }
