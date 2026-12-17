"""Research controls for published score overlap and reference comparisons."""

from ..parameter_types import ChoiceParameter, IntegerParameter, InvalidResearchParameter, NumberParameter

MIN_SCORE_VARIANTS = IntegerParameter("min_score_variants", 10, 1, 2**31 - 1)
MIN_OVERLAP = NumberParameter("min_score_overlap", 0.10, 0, 1)
MODERATE_OVERLAP = NumberParameter("moderate_score_overlap", 0.50, 0, 1)
HIGH_OVERLAP = NumberParameter("high_score_overlap", 0.90, 0, 1)

# A smaller score may be investigated without also relaxing percentile calibration.
MIN_COMPARED_VARIANTS = IntegerParameter("min_compared_variants", 10, 1, 2**31 - 1)
MIN_REFERENCE_SAMPLES = IntegerParameter("min_reference_samples", 40, 40, 2**31 - 1)
MIN_GROUP_SAMPLES = IntegerParameter("min_reference_group_samples", 20, 20, 2**31 - 1)
SAMPLES_PER_COMPONENT = IntegerParameter("reference_samples_per_component", 20, 20, 2**31 - 1)

SKIP_AMBIGUOUS = ChoiceParameter("skip_ambiguous_palindromic", True)
TRAIT_WEIGHT = NumberParameter("trait_query_weight", 1.3, 0.001, 10)

GROUPS = {
    "prs_harmonization": (SKIP_AMBIGUOUS,),
    "prs_query": (TRAIT_WEIGHT,),
    "prs_overlap": (MIN_SCORE_VARIANTS, MIN_OVERLAP, MODERATE_OVERLAP, HIGH_OVERLAP),
    "prs_reference": (MIN_COMPARED_VARIANTS, MIN_REFERENCE_SAMPLES, MIN_GROUP_SAMPLES, SAMPLES_PER_COMPONENT),
}


def validate():
    if MODERATE_OVERLAP.value() > HIGH_OVERLAP.value():
        raise InvalidResearchParameter("moderate_score_overlap must be at most high_score_overlap")
