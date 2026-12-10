from __future__ import annotations

from typing import Any, Literal

from .constants import (
    NOT_INTEGRATED_CELL_MARKER_SOURCES,
    NOT_INTEGRATED_PATHWAY_SOURCES,
    NOT_INTEGRATED_REGION_SOURCES,
    SUPPORTED_CELL_MARKER_SOURCES,
    SUPPORTED_PATHWAY_SOURCES,
    SUPPORTED_REGION_ASSEMBLIES,
)
from .helpers import (
    _cell_marker_source_label,
    _clean_text,
    _is_reactome_id,
    _normalise_label,
    _normalize_kegg_pathway_id,
    _pathway_source_label,
)


# What a source says of every row it returns, as opposed to the row's own record.
_SOURCE_WIDE_EVIDENCE_KEYS = ("source", "relationship_type", "evidence_class")


def _rows_and_source_evidence(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Rows carrying their own record id and reference, and the source-wide evidence stated once."""

    source_wide: dict[str, Any] = {}
    for key in _SOURCE_WIDE_EVIDENCE_KEYS:
        values = {row["source_evidence"].get(key) for row in rows}
        if len(values) == 1 and (value := values.pop()):
            source_wide[key] = value
    return [
        {**row, "source_evidence": {key: value for key, value in row["source_evidence"].items() if key not in source_wide}}
        for row in rows
    ], source_wide


def _limit_coverage(matched_key: str, *, returned: int, matched: int | None, limit: object) -> dict[str, Any]:
    """Coverage facts for a list that stopped at `limit`.

    A source that reports every match gives the matched count; a source read only
    up to the limit can say no more than that the limit was reached.
    """

    if matched is not None:
        return {matched_key: matched, "truncated": True} if matched > returned else {}
    return {"truncated": True} if isinstance(limit, int) and returned >= limit else {}


def _pathway_response(
    *,
    status: str,
    coverage_state: str,
    query: dict[str, Any],
    pathway: dict[str, Any],
    members: list[dict[str, Any]],
    source_coverage: dict[str, Any] | None = None,
    matched_count: int | None = None,
) -> dict[str, Any]:
    rows, source_evidence = _rows_and_source_evidence(_dedupe_members(members))
    return {
        "coverage_state": coverage_state,
        "status": status,
        "agent_decision_required": True,
        "query": query,
        "capability": _pathway_capability_contract(),
        "pathway": pathway,
        "source_evidence": source_evidence,
        "members": rows,
        "coverage": {
            "returned_member_count": len(rows),
            "source": pathway.get("source"),
            **_limit_coverage(
                "matched_member_count", returned=len(members), matched=matched_count, limit=query.get("limit")
            ),
        },
        "source_coverage": source_coverage
        or _source_coverage(coverage_state, consulted=[_pathway_source_label(pathway.get("source"))], unavailable=[], not_integrated=NOT_INTEGRATED_PATHWAY_SOURCES),
    }


def _pathway_empty(
    *,
    status: str,
    coverage_state: str,
    query: dict[str, Any],
    empty_reason: str,
    resolved_pathways: list[dict[str, Any]] | None = None,
    resolution_candidates: list[dict[str, Any]] | None = None,
    source_coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "coverage_state": coverage_state,
        "status": status,
        "agent_decision_required": True,
        "query": query,
        "capability": _pathway_capability_contract(),
        "resolved_pathways": resolved_pathways or [],
        "resolution_candidates": resolution_candidates or [],
        "empty_reason": empty_reason,
        "source_coverage": source_coverage
        or _source_coverage(coverage_state, consulted=[], unavailable=[], not_integrated=NOT_INTEGRATED_PATHWAY_SOURCES),
    }


def _cell_marker_response(
    *,
    status: str,
    coverage_state: str,
    query: dict[str, Any],
    cell_type: dict[str, Any],
    markers: list[dict[str, Any]],
    source_coverage: dict[str, Any] | None = None,
    matched_count: int | None = None,
) -> dict[str, Any]:
    deduped, source_evidence = _rows_and_source_evidence(_dedupe_markers(markers))
    return {
        "coverage_state": coverage_state,
        "status": status,
        "agent_decision_required": True,
        "query": query,
        "capability": _cell_marker_capability_contract(),
        "cell_type": cell_type,
        "source_evidence": source_evidence,
        "markers": deduped,
        "coverage": {
            "returned_marker_count": len(deduped),
            "source": cell_type.get("source"),
            **_limit_coverage(
                "matched_marker_count", returned=len(markers), matched=matched_count, limit=query.get("limit")
            ),
        },
        "source_coverage": source_coverage
        or _source_coverage(coverage_state, consulted=[_cell_marker_source_label(cell_type.get("source"))], unavailable=[], not_integrated=NOT_INTEGRATED_CELL_MARKER_SOURCES),
    }


def _cell_marker_empty(
    *,
    status: str,
    coverage_state: str,
    query: dict[str, Any],
    empty_reason: str,
    resolved_cell_types: list[dict[str, Any]] | None = None,
    resolution_candidates: list[dict[str, Any]] | None = None,
    source_coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "coverage_state": coverage_state,
        "status": status,
        "agent_decision_required": True,
        "query": query,
        "capability": _cell_marker_capability_contract(),
        "resolved_cell_types": resolved_cell_types or [],
        "resolution_candidates": resolution_candidates or [],
        "empty_reason": empty_reason,
        "source_coverage": source_coverage
        or _source_coverage(coverage_state, consulted=[], unavailable=[], not_integrated=NOT_INTEGRATED_CELL_MARKER_SOURCES),
    }


def _region_empty(*, status: str, coverage_state: str, query: dict[str, Any], empty_reason: str, source_coverage: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "coverage_state": coverage_state,
        "status": status,
        "agent_decision_required": True,
        "query": query,
        "capability": _region_capability_contract(),
        "features": [],
        "classification": {
            "dominant_feature_class": "",
            "distance_to_nearest_TSS": None,
            "nearest_tss_gene": "",
            "nearest_tss_feature_id": "",
            "nearest_tss_position": None,
        },
        "empty_reason": empty_reason,
        "source_coverage": source_coverage
        or _source_coverage(coverage_state, consulted=[], unavailable=[], not_integrated=NOT_INTEGRATED_REGION_SOURCES),
    }


def _library_install_response(
    *,
    response_kind: Literal["pathway", "cell_marker", "region"],
    query: dict[str, Any],
    capability: dict[str, Any],
    library: str,
    intent: str,
    operation: str,
    source_label: str,
    not_integrated: list[str],
    additional_missing_libraries: list[str] | None = None,
) -> dict[str, Any]:
    from ....runtime.libraries import manager

    request = manager.missing_request(library, intent=intent, operation=operation)
    extra_libraries = [manager.status(name) for name in (additional_missing_libraries or [])]
    payload: dict[str, Any] = {
        **request,
        # The input is in scope; its source is not installed, so nothing was read.
        "coverage_state": "source_unavailable",
        "agent_decision_required": True,
        "query": query,
        "capability": capability,
        "source_coverage": _source_coverage(
            "source_unavailable",
            consulted=[],
            unavailable=[{"source": source_label, "error": f"{library} library is not installed"}],
            not_integrated=not_integrated,
        ),
        "additional_missing_libraries": extra_libraries,
    }
    if response_kind == "pathway":
        payload.update({"members": [], "resolved_pathways": [], "resolution_candidates": []})
    elif response_kind == "cell_marker":
        payload.update({"markers": [], "resolved_cell_types": [], "resolution_candidates": []})
    elif response_kind == "region":
        payload.update(
            {
                "features": [],
                "classification": {
                    "dominant_feature_class": "",
                    "distance_to_nearest_TSS": None,
                    "nearest_tss_gene": "",
                    "nearest_tss_feature_id": "",
                    "nearest_tss_position": None,
                },
            }
        )
    return payload


def _pathway_capability_contract() -> dict[str, Any]:
    return {
        "name": "pathway.retrieve_members",
        "scope": "Retrieve canonical member genes for controlled pathway or gene-set entities from declared sources.",
        "supported_sources": SUPPORTED_PATHWAY_SOURCES,
        "out_of_scope": ["free-text pathway descriptions", "ad-hoc literature-derived sets", "user-defined modules"],
    }


def _cell_marker_capability_contract() -> dict[str, Any]:
    return {
        "name": "cell_type.retrieve_markers",
        "scope": "Retrieve canonical marker genes for controlled cell-type entities from declared marker sources.",
        "supported_sources": SUPPORTED_CELL_MARKER_SOURCES,
        "out_of_scope": ["free-text cell-state descriptions", "unannotated cluster IDs", "hypothetical cell types"],
    }


def _region_capability_contract() -> dict[str, Any]:
    return {
        "name": "region.retrieve_features",
        "scope": "Classify GRCh37/GRCh38 genomic intervals against supplied GENCODE transcript features and ENCODE cCRE records.",
        "supported_assemblies": list(SUPPORTED_REGION_ASSEMBLIES.values()),
        "supported_sources": {"gencode_gtf": "GENCODE transcript annotation", "encode_ccre_bed": "ENCODE candidate cis-regulatory elements"},
        "out_of_scope": NOT_INTEGRATED_REGION_SOURCES,
    }


def _source_coverage(coverage_state: str, *, consulted: list[str], unavailable: list[dict[str, str]], not_integrated: list[str]) -> dict[str, Any]:
    consulted_unique = sorted(set(item for item in consulted if item))
    return {
        "coverage_state": coverage_state,
        "sources_consulted": consulted_unique,
        "sources_consulted_and_empty": consulted_unique if coverage_state == "in_scope_empty" else [],
        "sources_consulted_but_unavailable": unavailable,
        "sources_not_integrated": not_integrated,
    }


def _pathway_source_for_target(target: str, source: str) -> str:
    if source:
        return source if source in SUPPORTED_PATHWAY_SOURCES else "unsupported"
    if _is_reactome_id(target):
        return "reactome"
    if _normalize_kegg_pathway_id(target):
        return "kegg"
    if _normalise_label(target).startswith("hallmark") or _clean_text(target).upper().startswith("HALLMARK_"):
        return "msigdb_hallmark"
    return "source_required"


def _pathway_source_candidates() -> list[dict[str, str]]:
    return [{"source": key, "scope": value} for key, value in SUPPORTED_PATHWAY_SOURCES.items()]


def _member_from_relationship_record(record: dict[str, Any], *, source: str) -> dict[str, Any]:
    ensembl_id = _clean_text(record.get("ensembl_id"))
    return {
        "gene_symbol": _clean_text(record.get("gene")).upper(),
        **({"ensembl_id": ensembl_id} if ensembl_id else {}),
        "source_evidence": {
            "source": source,
            "source_record_id": _clean_text(record.get("source_record_id")),
            "relationship_type": _clean_text(record.get("relationship_type")) or "pathway_member",
            "evidence_class": _clean_text(record.get("evidence_class")),
            "reference": _clean_text(record.get("reference")),
        },
    }


def _marker_from_hpa_record(record: dict[str, Any], resolved: dict[str, Any]) -> dict[str, Any]:
    expression = record.get("expression") if isinstance(record.get("expression"), dict) else {}
    return {
        "gene_symbol": _clean_text(record.get("gene")).upper(),
        "marker_strength": {
            "specificity": _clean_text(record.get("specificity") or record.get("evidence_code")),
            "specificity_score": record.get("specificity_score"),
            "expression_value": expression.get("value"),
            "expression_unit": expression.get("unit"),
        },
        "lineage_context": _clean_text(resolved.get("cell_type_group") or resolved.get("cell_type_class")),
        "source_evidence": {
            "source": "Human Protein Atlas",
            "source_record_id": _clean_text(record.get("source_record_id")),
            "evidence_class": _clean_text(record.get("evidence_class")),
            "relationship_type": _clean_text(record.get("relationship_type")),
            "reference": _clean_text(record.get("reference")),
        },
    }


def _dedupe_members(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = set()
    deduped = []
    for member in members:
        gene = _clean_text(member.get("gene_symbol")).upper()
        if not gene or gene in seen:
            continue
        seen.add(gene)
        deduped.append({**member, "gene_symbol": gene})
    return deduped


def _dedupe_markers(markers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = set()
    deduped = []
    for marker in markers:
        gene = _clean_text(marker.get("gene_symbol")).upper()
        if not gene or gene in seen:
            continue
        seen.add(gene)
        deduped.append({**marker, "gene_symbol": gene})
    return deduped
