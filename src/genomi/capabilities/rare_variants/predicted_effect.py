"""The one place a computational effect predictor joins rare-variant triage.

Triage builds no predictor. It asks this function for a predicted effect per
candidate allele, shows what comes back beside the row, and uses it as one
ordering key inside a review tier.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypedDict

Allele = tuple[str, int, str, str]

DAMAGING = "damaging"
AMBIGUOUS = "ambiguous"
TOLERATED = "tolerated"
PREDICTED_CLASSES = (DAMAGING, AMBIGUOUS, TOLERATED)


class PredictedEffect(TypedDict):
    predictor: str  # which predictor produced the score, e.g. "alphamissense"
    score: float  # 0-1, higher is more damaging
    predicted_class: str  # one of PREDICTED_CLASSES


def predicted_effects_for_alleles(
    alleles: Sequence[Allele], *, genome_build: str
) -> dict[Allele, PredictedEffect] | None:
    """Return the predicted effect of each ``(chrom, pos, ref, alt)`` a predictor covers.

    Alleles are given in ``genome_build`` coordinates, the build of the
    installed ClinVar release.
    ``None`` means no predictor is connected. A dict, even an empty one, means
    a predictor was consulted and covers only the alleles it returns.
    Connect a predictor by returning its results here; it must answer from an
    installed library, never one network call per allele.
    """

    return None
