from __future__ import annotations

from typing import Any

from ...runtime.libraries import manager as library_manager

JsonObject = dict[str, Any]
CAPABILITY_ID = "polygenic-score"
_PGS_CATALOG = library_manager.get("pgs-catalog")
_PGS_SCORE_METADATA = library_manager.get("pgs-catalog-score-metadata")
_REFERENCE_PANEL = library_manager.get("1000g-30x-phased-genotypes")
PGS_CATALOG_REST = str(_PGS_CATALOG.source.api_base or "")
PGS_CATALOG_HOME = _PGS_CATALOG.source.urls[0]
PGS_CATALOG_DOWNLOADS = _PGS_CATALOG.source.urls[1]
PGS_CATALOG_ANCESTRY_DOCS = _PGS_CATALOG.source.urls[2]
PGS_CATALOG_FAQ = _PGS_CATALOG.source.urls[3]
PGS_CATALOG_METADATA_CSV = _PGS_SCORE_METADATA.source.urls[0]


def source_urls() -> JsonObject:
    return {
        "pgs_catalog": PGS_CATALOG_HOME,
        "rest_api": PGS_CATALOG_REST,
        "downloads": PGS_CATALOG_DOWNLOADS,
        "score_metadata_csv": PGS_CATALOG_METADATA_CSV,
        "ancestry_and_evaluation_guidance": PGS_CATALOG_ANCESTRY_DOCS,
        "faq": PGS_CATALOG_FAQ,
        "reference_genotype_panel": _REFERENCE_PANEL.source.urls[1],
        "reference_genotype_panel_publication": _REFERENCE_PANEL.source.urls[2],
    }


def limitations() -> list[str]:
    return [
        "Polygenic scores are published score formulas applied to observed genotypes; this capability does not train or validate new risk models.",
        "The default genome build is GRCh38 when omitted, and it is reported in defaults_applied. Use GRCh37 only with a matching imported scoring file and Active Genome Index.",
        "A raw weighted score has no meaning on its own. With reference genotypes imported for the score, the result adds a z-score and percentile among 1000 Genomes reference samples scored on the same comparable terms, adjusted for genetic ancestry by principal components. A score, z-score, or percentile is not an absolute risk, diagnosis, or clinical category.",
        "A percentile places the score among 1000 Genomes reference samples, not among the score's own development cohort or a clinical population. Score accuracy falls as genetic distance from the development population grows; the result reports that distance beside the percentile.",
        f"Reference genotypes are fetched per score from the public 1000 Genomes 30x panel for scores of up to {library_manager.PRS_REFERENCE_VARIANT_LIMIT:,} variants on chromosomes 1-22. Larger scores and genome sources that omit homozygous-reference sites return a raw score with no percentile.",
        "Missing variants, low overlap, imputation differences, strand/build harmonization, array versus WGS coverage, and source population mismatch can materially change score behavior.",
        "Performance and portability depend on the score's development and evaluation cohorts. Reported ancestry labels are cohort/source descriptors, not personal identity labels.",
        "Private genotype data stays local. Genomi may fetch public scoring files and metadata, but it does not upload personal genotypes to external APIs.",
    ]


def build_source_context() -> JsonObject:
    return {
        "status": "completed",
        "source": {
            "name": "PGS Catalog",
            "description": "Public catalog of published polygenic scores, score metadata, source publications, performance records, and downloadable scoring files.",
            "source_urls": source_urls(),
        },
        "method_boundaries": {
            "does": [
                "Search public PGS Catalog metadata.",
                "Import public or local scoring files into a local Genomi score cache.",
                "Check local genotype overlap against a selected score.",
                "Apply effect weights to approved local genotypes and return raw weighted score context.",
                "Fetch public 1000 Genomes reference genotypes at one imported score's variants and keep them in a per-score cache.",
                "Place the score among those reference samples as an ancestry-adjusted z-score and percentile, with the reference sample count, fraction of score terms compared, and distance from the score's development population.",
            ],
            "does_not": [
                "Train new PRS models from GWAS summary statistics.",
                "Impute unobserved variants.",
                "Return diagnosis, absolute disease risk, treatment guidance, or a clinical category.",
                "Upload private genotypes to PGS Catalog or any other external service.",
            ],
        },
        "default_policy": {
            "genome_build": "GRCh38",
            "disclosure": "Private PRS tools report this default in defaults_applied when genome_build is omitted.",
            "override": "Use genome_build='GRCh37' only when the imported scoring file and Active Genome Index are both GRCh37/hg19.",
        },
        "limitations": limitations(),
    }
