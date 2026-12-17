"""Controls for phenotype evidence retrieval, ranking and differential review."""

from ..parameter_types import IntegerParameter, NumberParameter

DENSITY_MARGIN = NumberParameter("hpo_density_margin", 0.10, 0, 1)
TIER_LIMIT = IntegerParameter("near_tie_limit", 5, 2, 100)
OVERLAP_WEIGHT = NumberParameter("phenotype_overlap_weight", 0.12, 0, 1)
CONTEXT_TOKENS = IntegerParameter("min_context_tokens", 1, 1, 100)
TRAIT_TOKENS = IntegerParameter("min_trait_tokens", 2, 1, 100)
NEARBY_ENTRIES = IntegerParameter("nearby_trait_limit", 5, 0, 10)
TARGET_DEPTH = IntegerParameter("min_trait_target_depth", 100, 1, 500)
GATE_PENALTY = NumberParameter("missing_gate_penalty", 0.03, 0, 1)
CONFLICT_PENALTY = NumberParameter("conflict_gate_penalty", 0.02, 0, 1)

GROUPS = {
    "phenotype_discrimination": (DENSITY_MARGIN, TIER_LIMIT),
    "phenotype_gene_overlap": (OVERLAP_WEIGHT,),
    "phenotype_context": (CONTEXT_TOKENS,),
    "phenotype_trait": (TRAIT_TOKENS, NEARBY_ENTRIES, TARGET_DEPTH),
    "phenotype_review": (GATE_PENALTY, CONFLICT_PENALTY),
}
