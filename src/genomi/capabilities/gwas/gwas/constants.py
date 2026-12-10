from __future__ import annotations

from ....runtime.libraries import manager as library_manager

GWAS_CATALOG_SOURCE_URL = library_manager.source_url("gwas-catalog")
GWAS_CATALOG_V2_API_URL = library_manager.api_base("gwas-catalog")
GWAS_MAX_ASSOCIATION_LIMIT = 500
# Each emitted association record carries study metadata, mapped/reported
# genes, traits, and a record_research_payload — at ~6 KB per record the
# previous cap of 100 produced ~500 KB results that overflowed agent
# tool-result limits. 25 ranked associations is enough for downstream review
# and keeps the result agent-readable.
GWAS_MAX_EMITTED_ASSOCIATIONS = 25
# Associations read per candidate gene and catalog trait, strongest first.
GWAS_GENE_READ_SIZE = 25
# Supporting records delivered per candidate gene, strongest first; the candidate's
# `supporting_evidence_count` is the number read.
GWAS_MAX_EMITTED_GENE_EVIDENCE = 10
GWAS_GENE_FIELD_EVIDENCE_INTENT = "gwas_catalog_gene_field_evidence"
_CAUSAL_GENE_REQUEST_TERMS = (
    "causal gene",
    "causative gene",
    "effector gene",
    "likely causal",
    "putative causal",
    "causal at",
    "causal within",
    "causal for",
    "causal locus",
    "target gene",
    "driver gene",
)
_LOCUS_GENE_REQUEST_TERMS = (
    "within a locus",
    "within the locus",
    "at a locus",
    "at the locus",
    "trait-associated locus",
    "risk locus",
    "locus for this trait",
    "gene within",
)
_EXPLICIT_GWAS_GENE_FIELD_TERMS = (
    "gwas catalog reported gene",
    "gwas catalog mapped gene",
    "reported gene field",
    "reported_gene",
    "reported_genes",
    "mapped gene field",
    "mapped_gene",
    "mapped_genes",
    "source gene field",
    "gwas catalog gene field",
    "gwas catalog association evidence",
)
