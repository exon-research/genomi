"""Arithmetic for comparing an additive score with diploid reference samples."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from ...runtime.parameters import prs as policy

JsonObject = dict[str, Any]


def _panel_sums(weights: list[int], dosages: np.ndarray) -> np.ndarray:
    """Compute exact weighted sums without a Python loop over every genotype."""
    # At most two copies per term. Each partial dot product must fit in
    # signed int64, even if all terms have the same sign and dosage two.
    base = (2**63 - 1) // (2 * len(weights))

    def partial(coefficients: list[int] | tuple[int, ...]) -> np.ndarray:
        return np.einsum("i,ij->j", np.asarray(coefficients, dtype=np.int64), dosages, dtype=np.int64).astype(object)

    # Combine the much smaller per-sample vectors using Python integers.
    result = np.zeros(dosages.shape[1], dtype=object)
    place = 1
    while max(map(abs, weights)) > base:
        high, low = zip(*(divmod(w, base) for w in weights), strict=True)
        result += place * partial(low)
        weights = list(high)
        place *= base
    return result + place * partial(weights)


def rank_percentile(value: float | int, reference: np.ndarray) -> float:
    """Count exact ties at half weight."""
    below = int(np.count_nonzero(reference < value))
    equal = int(np.count_nonzero(reference == value))
    return 100.0 * (below + 0.5 * equal + 0.5) / (reference.size + 1.0)


@dataclass(frozen=True)
class ComparisonScores:
    """Panel and person in the same exact units, used only for comparisons."""

    panel: np.ndarray
    person: int

    @classmethod
    def from_dosages(cls, terms: list[JsonObject], dosages: np.ndarray) -> ComparisonScores:
        # Every finite float has a power-of-two denominator. The largest
        # denominator is a common unit, even across widely separated scales.
        ratios = [float(t["effect_weight"]).as_integer_ratio() for t in terms]
        unit = max(d for _, d in ratios)
        weights = [n * (unit // d) for n, d in ratios]
        person = sum(w * int(t["effect_allele_dosage"]) for w, t in zip(weights, terms, strict=True))
        # Keep Python integers through ranking. Rounding each sum to a float
        # can turn a whole group into ties under a large shared offset.
        return cls(_panel_sums(weights, dosages), person)

    def scaled(self) -> tuple[np.ndarray, float]:
        """Center and scale within the comparison population before fitting."""
        low = min(self.panel)
        span = max(self.panel) - low
        if not span:
            return np.zeros(self.panel.size), 0.0
        scale = 1 << span.bit_length()
        return np.asarray((self.panel - low) / scale, dtype=float), (self.person - low) / scale

    def nearest_group_position(self, groups: list[JsonObject], labels: list[str]) -> JsonObject | None:
        nearest = next((g for g in groups if g.get("group_type") == "superpopulation"), None)
        if nearest is None:
            return None
        label = str(nearest["label"])
        group = ComparisonScores(self.panel[np.asarray(labels) == label], self.person)
        result = {
            "label": label,
            "group_type": "superpopulation",
            "reference_sample_count": group.panel.size,
        }
        if group.panel.size < policy.MIN_GROUP_SAMPLES.value():
            return {
                **result,
                "status": "insufficient_reference_group_samples",
                "minimum_reference_sample_count": policy.MIN_GROUP_SAMPLES.value(),
            }
        scores, person = group.scaled()
        spread = float(np.std(scores))
        if not spread:
            return None
        return {
            **result,
            "label_scope": "1000 Genomes reference-panel population label",
            "z_score": (person - float(np.mean(scores))) / spread,
            "percentile": rank_percentile(group.person, group.panel),
        }
