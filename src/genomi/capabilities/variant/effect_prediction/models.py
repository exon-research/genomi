"""The prediction models an effect-prediction result can carry.

Each declaration states what the model predicts, which release its values come
from, its licence, the thresholds its authors published, and the only variant
types it scores. A variant outside ``covers_only`` has no prediction from that
model; it is never a low score.
"""

from __future__ import annotations

from typing import Any

from ....runtime.libraries.registry import ATLAS_API_ID
from ...gnomad.gene_constraint import CONSTRAINT_RELEASE_BY_GENOME_BUILD

JsonObject = dict[str, Any]

ALPHAMISSENSE = "alphamissense"
LOFTEE = "loftee"
GENE_CONSTRAINT = "gnomad_gene_constraint"
ALPHAGENOME_AVI = "alphagenome_avi"
ALPHAGENOME_AVI_LIBRARY = "alphagenome-avi-grch38"

_ALPHAMISSENSE_SCOPE = {"consequence_terms": ["missense_variant"], "variant_classes": ["SNV"]}
_LOFTEE_SCOPE = {
    "consequence_terms": ["stop_gained", "frameshift_variant", "splice_donor_variant", "splice_acceptor_variant"]
}
_ALPHAGENOME_AVI_SCOPE = {
    "variant_classes": ["SNV"],
    "genome_build": "GRCh38",
    "chromosomes": [*(f"chr{n}" for n in range(1, 23)), "chrX", "chrY"],
    "excludes": ["indels", "structural_variants", "mitochondrial_variants"],
}
VARIANT_MODEL_SCOPES: dict[str, JsonObject] = {ALPHAMISSENSE: _ALPHAMISSENSE_SCOPE, LOFTEE: _LOFTEE_SCOPE}

# Ensembl serves "benign"/"pathogenic" on GRCh37 for the classes the
# AlphaMissense release names "likely_benign"/"likely_pathogenic".
ALPHAMISSENSE_CLASS_NAMES = {"benign": "likely_benign", "pathogenic": "likely_pathogenic"}
LOFTEE_CLASS_NAMES = {"HC": "high_confidence", "LC": "low_confidence", "OS": "other_splice"}

# gnomAD publishes one LOEUF cut-off per constraint release; pLI > 0.9 is common to both.
_LOEUF_THRESHOLD_BY_GENOME_BUILD = {"GRCh38": 0.45, "GRCh37": 0.35}
_CONSTRAINT_CITATION_BY_GENOME_BUILD = {
    "GRCh38": "doi:10.1038/s41586-023-06045-0",
    "GRCh37": "doi:10.1038/s41586-020-2308-7",
}


def model_in_scope(model: str, *, consequence_terms: list[str], variant_class: str | None) -> bool:
    scope = VARIANT_MODEL_SCOPES[model]
    if not set(scope["consequence_terms"]).intersection(consequence_terms):
        return False
    return "variant_classes" not in scope or variant_class in scope["variant_classes"]


def model_declarations(*, genome_build: str, vep_library: str) -> list[JsonObject]:
    return [
        {
            "model": ALPHAMISSENSE,
            "predicts": "missense_pathogenicity",
            "version": "AlphaMissense Database 2023 release (doi:10.5281/zenodo.10813168)",
            "licence": "CC-BY-4.0",
            "citation": "doi:10.1126/science.adg7492",
            "source": vep_library,
            "covers_only": _ALPHAMISSENSE_SCOPE,
            "score": {"minimum": 0, "maximum": 1, "higher_means": "more_likely_pathogenic"},
            "published_thresholds": [
                {"class": "likely_benign", "score_below": 0.34},
                {"class": "ambiguous", "score_at_least": 0.34, "score_at_most": 0.564},
                {"class": "likely_pathogenic", "score_above": 0.564},
            ],
            "threshold_calibration": "90_percent_precision_on_clinvar_pathogenic_and_benign_variants",
            "clinical_use": "not_validated_by_model_authors",
        },
        {
            "model": LOFTEE,
            "predicts": "loss_of_function_confidence",
            "version": "LOFTEE plugin as run by the Ensembl VEP service",
            "licence": "MIT",
            "citation": "doi:10.1038/s41586-020-2308-7",
            "source": vep_library,
            "covers_only": _LOFTEE_SCOPE,
            "published_classes": [
                {"class": "high_confidence", "meaning": "passes_every_loftee_filter"},
                {"class": "low_confidence", "meaning": "fails_at_least_one_loftee_filter"},
            ],
        },
        {
            "model": GENE_CONSTRAINT,
            "predicts": "gene_intolerance_to_loss_of_function",
            "applies_to": "gene",
            "version": CONSTRAINT_RELEASE_BY_GENOME_BUILD[genome_build],
            "licence": "CC0-1.0",
            "citation": _CONSTRAINT_CITATION_BY_GENOME_BUILD[genome_build],
            "source": "gnomad",
            "reported_for": "variants_covered_by_a_variant_effect_model",
            "published_thresholds": [
                {
                    "metric": "loeuf",
                    "below": _LOEUF_THRESHOLD_BY_GENOME_BUILD[genome_build],
                    "meaning": "constrained_against_loss_of_function",
                },
                {"metric": "pli", "above": 0.9, "meaning": "loss_of_function_intolerant"},
            ],
        },
    ]


def avi_model_declaration(
    *,
    version: str | None = None,
    source: str = ALPHAGENOME_AVI_LIBRARY,
) -> JsonObject:
    """Typed provenance, scope, calibration, and dependency metadata for AlphaGenome AVI."""
    return {
        "model": ALPHAGENOME_AVI,
        "predicts": "genome_wide_snv_deleteriousness_and_regulatory_impact",
        "version": version or "local_installed_release",
        "licence": ("AlphaGenome Atlas API terms (non-commercial research only)" if source == ATLAS_API_ID
                    else "Google DeepMind AlphaGenome AVI static download terms (commercial and non-commercial use)"),
        "source": source,
        "covers_only": dict(_ALPHAGENOME_AVI_SCOPE),
        "scores": {
            "raw_score": {
                "higher_means": "greater_predicted_deleterious_impact",
            },
            "phred": {
                **({"cdf_tail_floor": 1e-7} if source == ATLAS_API_ID else {}),
                "scale": "phred_scaled_genome_wide_quantile",
                "reference_points": [
                    {"phred": 10.0, "genome_wide_top_fraction": 0.1},
                    {"phred": 20.0, "genome_wide_top_fraction": 0.01},
                    {"phred": 30.0, "genome_wide_top_fraction": 0.001},
                ],
                "not_a_disease_probability": True,
            },
        },
        "evidence_dependencies": {
            "composite_model": True,
            "incorporates_inputs": [
                "alphagenome_molecular_tracks",
                "alphamissense",
                "evolutionary_conservation",
                "protein_coding_features",
            ],
            "training_label_sources": ["gnomad_v4.1_allele_frequency"],
            "independence_constraint": "not_independent_of_alphamissense_or_gnomad_v4.1_allele_frequency",
        },
        "clinical_use": "not_validated_by_model_authors",
    }
