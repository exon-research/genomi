"""ClinVar static annotation and AGI-backed evidence materialization."""

from __future__ import annotations

from ._helpers import (
    LONG_RUNNING_STATIC_REASON,
    WORKFLOW_AREA_ID,
    WORKFLOW_AREA_NAME,
    _copy_shared_metadata,
    _copy_unique_rows,
    _evidence_from_matches,
    _link_run_db_to_shared_static,
    _linked_shared_static_db,
    _record_run_metadata,
    _shared_static_write_db,
    default_static_outputs,
    init_static_run,
    sync_static_evidence_to_shared,
    workflow_contract,
)
from .cache import _reusable_static_db_with_clinvar
from .build import (
    build_static_annotation,
    fetch_static_population,
    match_static_clinvar,
    match_static_clinvar_from_active_genome_index,
    scan_static_candidates,
)
from .queries import (
    query_static_coverage,
    query_static_region,
    query_static_rsid,
    query_static_variant,
    run_static_callability,
    run_static_callability_from_agi,
    run_static_genotype_support,
    run_static_genotype_support_from_agi,
    run_static_sample_qc,
    run_static_sample_qc_from_agi,
    static_db_lookup,
    summarize_static_state,
    summarize_static_state_from_agi,
)

__all__ = [
    "LONG_RUNNING_STATIC_REASON",
    "WORKFLOW_AREA_ID",
    "WORKFLOW_AREA_NAME",
    "build_static_annotation",
    "default_static_outputs",
    "fetch_static_population",
    "init_static_run",
    "match_static_clinvar",
    "match_static_clinvar_from_active_genome_index",
    "query_static_coverage",
    "query_static_region",
    "query_static_rsid",
    "query_static_variant",
    "run_static_callability",
    "run_static_callability_from_agi",
    "run_static_genotype_support",
    "run_static_genotype_support_from_agi",
    "run_static_sample_qc",
    "run_static_sample_qc_from_agi",
    "scan_static_candidates",
    "static_db_lookup",
    "summarize_static_state",
    "summarize_static_state_from_agi",
    "sync_static_evidence_to_shared",
    "workflow_contract",
]
