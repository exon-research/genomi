"""Fraction of usable panel dosages required for projection and overlap grading."""

from ..parameter_types import InvalidResearchParameter, NumberParameter

# Preserve the minimum panel coverage for interpretable projection. A stricter
# projection requirement can independently exclude otherwise usable grades.
MIN_OVERLAP = NumberParameter("min_ancestry_overlap", 0.20, 0.20, 1.0)
MODERATE_OVERLAP = NumberParameter("moderate_ancestry_overlap", 0.50, MIN_OVERLAP.minimum, 1.0)
HIGH_OVERLAP = NumberParameter("high_ancestry_overlap", 0.80, MIN_OVERLAP.minimum, 1.0)
GROUPS = {"ancestry_overlap": (MIN_OVERLAP, MODERATE_OVERLAP, HIGH_OVERLAP)}


def validate() -> None:
    if MODERATE_OVERLAP.value() >= HIGH_OVERLAP.value():
        raise InvalidResearchParameter("moderate_ancestry_overlap must be below high_ancestry_overlap")
