"""Thresholds for population tags, association evidence and retrieval."""

from ..parameter_types import ChoiceParameter, IntegerParameter, InvalidResearchParameter, NumberParameter

COMMON_AF = NumberParameter("common_frequency_min", 0.01, 0, 1)
RARE_AF = NumberParameter("rare_frequency_max", 0.001, 0, 1)
HIGH_P = NumberParameter("high_support_max_pvalue", 5e-8, 1e-300, 1)
MEDIUM_P = NumberParameter("medium_support_max_pvalue", 1e-5, 1e-300, 1)
GWAS_TOKENS = IntegerParameter("min_trait_overlap_tokens", 1, 1, 100)
SCREEN_CONTEXT = IntegerParameter("min_verified_context_matches", 1, 1, 5)
SCREEN_TOKENS = IntegerParameter("min_screen_overlap_tokens", 1, 1, 100)
REGION_OVERLAP = IntegerParameter("min_overlap_bp", 1, 1, 1_000_000_000)
QUERY_COVERAGE = NumberParameter("min_query_coverage", 0.0, 0, 1)
RECORD_COVERAGE = NumberParameter("min_record_coverage", 0.0, 0, 1)
EXPANSION_WEIGHT = NumberParameter("expansion_weight", 0.7, 0.001, 10)
RANK_CONSTANT = IntegerParameter("rank_fusion_constant", 60, 1, 10_000)

TRAIT_QUERY_LIMIT = IntegerParameter("trait_query_limit", 8, 1, 8)
MIN_EVIDENCE_TIER = ChoiceParameter("min_evidence_tier", "established", ("established", "probable", "emerging"))

GROUPS = {
    "nutrition_tier": (MIN_EVIDENCE_TIER,),
    "trait_queries": (TRAIT_QUERY_LIMIT,),
    "population_tags": (COMMON_AF, RARE_AF),
    "association_strength": (HIGH_P, MEDIUM_P),
    "gwas_trait_overlap": (GWAS_TOKENS,),
    "perturbation_context": (SCREEN_CONTEXT,),
    "screen_overlap": (SCREEN_TOKENS,),
    "feature_overlap": (REGION_OVERLAP,),
    "sequence_coverage": (QUERY_COVERAGE, RECORD_COVERAGE),
    "search_ranking": (EXPANSION_WEIGHT, RANK_CONSTANT),
}


def validate():
    if RARE_AF.value() >= COMMON_AF.value():
        raise InvalidResearchParameter("rare_frequency_max must be below common_frequency_min")
    if HIGH_P.value() >= MEDIUM_P.value():
        raise InvalidResearchParameter("high_support_max_pvalue must be below medium_support_max_pvalue")
