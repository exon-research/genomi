"""The one place a computational effect predictor joins rare-variant triage.

Triage builds no predictor. It asks this function for a predicted effect per
candidate allele, shows what comes back beside the row, and uses it as one
ordering key inside a review tier. When the optional ``alphagenome-avi-grch38``
library is installed locally, GRCh38 SNV candidates are scored completely
offline without external network calls.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, TypedDict

from ...active_genome_index.snv_observations import canonical_nuclear_chrom
from ...runtime.libraries import manager as library_manager
from ..variant.effect_prediction import avi_source
from ..variant.effect_prediction.models import ALPHAGENOME_AVI, ALPHAGENOME_AVI_LIBRARY

Allele = tuple[str, int, str, str]

DAMAGING = "damaging"
AMBIGUOUS = "ambiguous"
TOLERATED = "tolerated"
PREDICTED_CLASSES = (DAMAGING, AMBIGUOUS, TOLERATED)

# Genome-wide PHRED cutoffs: 20 = top 1% most deleterious, 15 = top ~3.16%.
AVI_DAMAGING_PHRED = 20.0
AVI_AMBIGUOUS_PHRED = 15.0
_AVI_SCORE_PHRED_CEILING = 40.0


class PredictedEffect(TypedDict, total=False):
    predictor: str  # which predictor produced the score, e.g. "alphagenome_avi"
    score: float  # 0-1 normalized ordering score, higher is more damaging
    predicted_class: str  # one of PREDICTED_CLASSES
    phred: float
    raw_score: float
    composite_model: bool
    not_independent_of: list[str]


def predicted_effects_for_alleles(
    alleles: Sequence[Allele], *, genome_build: str
) -> dict[Allele, PredictedEffect] | None:
    """Return the predicted effect of each ``(chrom, pos, ref, alt)`` an installed predictor covers.

    Alleles are given in ``genome_build`` coordinates, the build of the
    installed ClinVar release.
    ``None`` means no predictor is connected. A dict, even an empty one, means
    a predictor was consulted and covers only the alleles it returns.
    """
    if genome_build != "GRCh38":
        return None
    status = library_manager.status(ALPHAGENOME_AVI_LIBRARY)
    if not status.get("installed"):
        return None
    avi_path = Path(str(status["required_paths"][0]))
    if not avi_path.is_file():
        return None

    canonical_to_originals: dict[Allele, list[Allele]] = {}
    for allele in alleles:
        chrom, pos, ref, alt = allele
        canonical = canonical_nuclear_chrom(chrom)
        ref_u = str(ref).upper()
        alt_u = str(alt).upper()
        if canonical and len(ref_u) == 1 and len(alt_u) == 1 and ref_u != alt_u:
            canonical_to_originals.setdefault((canonical, int(pos), ref_u, alt_u), []).append(allele)

    if not canonical_to_originals:
        return {}

    hits = avi_source.lookup_avi_alleles(avi_path, list(canonical_to_originals))
    results: dict[Allele, PredictedEffect] = {}
    for canonical_key, hit in hits.items():
        effect = _avi_to_predicted_effect(hit)
        for original in canonical_to_originals[canonical_key]:
            results[original] = dict(effect)  # type: ignore[assignment]
    return results


def _avi_to_predicted_effect(hit: Any) -> PredictedEffect:
    phred = round(float(hit.phred), 4)
    raw_score = round(float(hit.raw_score), 6)
    if phred >= AVI_DAMAGING_PHRED:
        predicted_class = DAMAGING
    elif phred >= AVI_AMBIGUOUS_PHRED:
        predicted_class = AMBIGUOUS
    else:
        predicted_class = TOLERATED
    normalized = round(min(max(phred, 0.0) / _AVI_SCORE_PHRED_CEILING, 1.0), 4)
    return {
        "predictor": ALPHAGENOME_AVI,
        "score": normalized,
        "predicted_class": predicted_class,
        "phred": phred,
        "raw_score": raw_score,
        "composite_model": True,
        "not_independent_of": ["alphamissense", "gnomad_v4.1_allele_frequency"],
    }
