from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import Any

from .. import kegg
from .. import entity_relationships
from .constants import (
    NOT_INTEGRATED_PATHWAY_SOURCES,
)
from .helpers import (
    _clean_text,
    _is_reactome_id,
    _normalise_label,
    _normalize_kegg_pathway_id,
    _parse_kegg_pathway_find,
    _parse_gmt,
    _url,
)
from .responses import (
    _library_install_response,
    _member_from_relationship_record,
    _pathway_capability_contract,
    _pathway_empty,
    _pathway_response,
    _source_coverage,
)


def _retrieve_reactome_pathway_members(
    *,
    target: str,
    query: dict[str, Any],
    limit: int,
    reactome_api_base: str,
    fetch_json: Any,
) -> dict[str, Any]:
    is_id = _is_reactome_id(target)
    relationship_result = entity_relationships.retrieve_gene_relationships(
        entity_id=target if is_id else None,
        entity_name=None if is_id else target,
        entity_type="pathway",
        sources=["reactome"],
        limit=limit,
        reactome_api_base=reactome_api_base,
        fetch_json=fetch_json,
    )
    coverage_state = relationship_result.get("coverage_state") or "out_of_scope_for_input"
    if coverage_state != "data_returned":
        return _pathway_empty(
            status=relationship_result.get("status") or "no_pathway_members",
            coverage_state=coverage_state,
            query=query,
            empty_reason=relationship_result.get("empty_reason") or "Reactome returned no pathway participant records.",
            resolved_pathways=relationship_result.get("resolved_entities") or [],
            resolution_candidates=relationship_result.get("resolution_candidates") or [],
            source_coverage=relationship_result.get("source_coverage"),
        )
    resolved = (relationship_result.get("resolved_entities") or [{}])[0]
    members = [
        _member_from_relationship_record(record, source="Reactome ContentService")
        for record in relationship_result.get("gene_relationship_records") or []
        if isinstance(record, dict)
    ]
    return _pathway_response(
        status="pathway_members_found" if members else "no_pathway_members",
        coverage_state="data_returned" if members else "in_scope_empty",
        query=query,
        pathway={
            "id": _clean_text(resolved.get("entity_id")),
            "name": _clean_text(resolved.get("name")),
            "source": "reactome",
            "version": "Reactome ContentService current",
        },
        members=members,
        source_coverage=relationship_result.get("source_coverage"),
    )


def _retrieve_kegg_pathway_members(
    *,
    target: str,
    query: dict[str, Any],
    limit: int,
    kegg_api_base: str,
    fetch_text: Any,
) -> dict[str, Any]:
    resolved = _resolve_kegg_pathway(target, kegg_api_base=kegg_api_base, fetch_text=fetch_text)
    if resolved["state"] != "resolved":
        return _pathway_empty(
            status=resolved["state"],
            coverage_state="out_of_scope_for_input",
            query=query,
            empty_reason=resolved["reason"],
            resolution_candidates=resolved.get("candidates", []),
            source_coverage=_source_coverage(
                "out_of_scope_for_input",
                consulted=["KEGG REST"],
                unavailable=[],
                not_integrated=NOT_INTEGRATED_PATHWAY_SOURCES,
            ),
        )
    pathway = resolved["pathway"]
    # The pathway's own entry lists its genes with their symbols.
    genes = kegg.pathway_genes(resolved["entry"])
    if not genes:
        # A global or overview map lists no genes in its entry; KEGG links them.
        links = kegg.parse_links(
            fetch_text(_url(kegg_api_base, f"/link/hsa/{urllib.parse.quote(pathway['id'], safe=':')}", {}))
        )
        gene_refs = list(dict.fromkeys(gene_ref for _, gene_ref in links if gene_ref.startswith("hsa:")))
        symbols = kegg.gene_symbols(gene_refs[:limit], api_base=kegg_api_base, fetch_text=fetch_text)
        genes = [(gene_ref, symbols.get(gene_ref, gene_ref)) for gene_ref in gene_refs]
    members: list[dict[str, Any]] = []
    for gene_ref, gene_symbol in genes[:limit]:
        members.append(
            {
                "gene_symbol": gene_symbol,
                "source_evidence": {
                    "source": "KEGG REST",
                    "source_record_id": f"{pathway['id']}|{gene_ref}",
                    "relationship_type": "pathway_member",
                    "evidence_class": "kegg_pathway_membership",
                    "reference": f"https://www.kegg.jp/entry/{pathway['id']}+{gene_ref}",
                },
            }
        )
    return _pathway_response(
        matched_count=len(genes),
        status="pathway_members_found" if members else "no_pathway_members",
        coverage_state="data_returned" if members else "in_scope_empty",
        query=query,
        pathway=pathway,
        members=members,
        source_coverage=_source_coverage(
            "data_returned" if members else "in_scope_empty",
            consulted=["KEGG REST"],
            unavailable=[],
            not_integrated=NOT_INTEGRATED_PATHWAY_SOURCES,
        ),
    )


def _retrieve_msigdb_hallmark_members(
    *,
    target: str,
    query: dict[str, Any],
    limit: int,
    gmt_path: str | Path | None,
    gmt_url: str | None,
    version: str | None,
    fetch_text: Any,
) -> dict[str, Any]:
    if not gmt_path and not gmt_url:
        return _library_install_response(
            response_kind="pathway",
            query=query,
            capability=_pathway_capability_contract(),
            library="msigdb-hallmark",
            intent=f"MSigDB Hallmark member-gene lookup for {target}",
            operation="pathway.retrieve_members",
            source_label="MSigDB Hallmark GMT",
            not_integrated=NOT_INTEGRATED_PATHWAY_SOURCES,
        )
    text = Path(gmt_path).read_text(encoding="utf-8") if gmt_path else fetch_text(str(gmt_url))
    target_norm = _normalise_label(target.replace("HALLMARK_", ""))
    candidates = []
    for row in _parse_gmt(text):
        set_name = _clean_text(row.get("name"))
        if not set_name.startswith("HALLMARK_"):
            continue
        if _normalise_label(set_name.replace("HALLMARK_", "")) == target_norm or _normalise_label(set_name) == _normalise_label(target):
            genes = [_clean_text(gene).upper() for gene in row.get("genes", []) if _clean_text(gene)]
            members = [
                {
                    "gene_symbol": gene,
                    "source_evidence": {
                        "source": "MSigDB Hallmark",
                        "source_record_id": set_name,
                        "relationship_type": "gene_set_member",
                        "evidence_class": "msigdb_hallmark_membership",
                        "reference": _clean_text(row.get("description")),
                    },
                }
                for gene in genes[:limit]
            ]
            return _pathway_response(
                matched_count=len(genes),
                status="pathway_members_found" if members else "no_pathway_members",
                coverage_state="data_returned" if members else "in_scope_empty",
                query=query,
                pathway={
                    "id": set_name,
                    "name": set_name,
                    "source": "msigdb_hallmark",
                    "version": _clean_text(version) or "MSigDB Hallmark GMT",
                },
                members=members,
                source_coverage=_source_coverage(
                    "data_returned" if members else "in_scope_empty",
                    consulted=["MSigDB Hallmark GMT"],
                    unavailable=[],
                    not_integrated=NOT_INTEGRATED_PATHWAY_SOURCES,
                ),
            )
        candidates.append({"id": set_name, "name": set_name, "source": "msigdb_hallmark"})
    return _pathway_empty(
        status="pathway_not_found",
        coverage_state="out_of_scope_for_input",
        query=query,
        empty_reason="No Hallmark gene set in the supplied MSigDB GMT matched the requested identifier or name.",
        resolution_candidates=candidates[:10],
        source_coverage=_source_coverage(
            "out_of_scope_for_input",
            consulted=["MSigDB Hallmark GMT"],
            unavailable=[],
            not_integrated=NOT_INTEGRATED_PATHWAY_SOURCES,
        ),
    )


def _resolve_kegg_pathway(target: str, *, kegg_api_base: str, fetch_text: Any) -> dict[str, Any]:
    pathway_id = _normalize_kegg_pathway_id(target)
    if pathway_id:
        entry = kegg.parse_flat_entry(fetch_text(_url(kegg_api_base, f"/get/{urllib.parse.quote(pathway_id, safe=':')}", {})))
        names = entry.get("NAME") or []
        if not names:
            return {"state": "pathway_not_found", "reason": "No KEGG PATHWAY record resolved the supplied pathway_id.", "candidates": []}
        return {
            "state": "resolved",
            "pathway": {"id": pathway_id, "name": names[0], "source": "kegg", "version": "KEGG REST current"},
            "entry": entry,
        }
    # KEGG searches by keyword and has no route for a name containing a slash.
    keywords = " ".join(target.replace("/", " ").split())
    text = fetch_text(_url(kegg_api_base, f"/find/pathway/{urllib.parse.quote(keywords, safe='')}", {}))
    candidates = _parse_kegg_pathway_find(text)
    exact = [candidate for candidate in candidates if _normalise_label(candidate["name"].split(" - ", 1)[0]) == _normalise_label(target)]
    if len(exact) == 1:
        # Read the human pathway the name resolved to; it may not exist for this map.
        return _resolve_kegg_pathway(exact[0]["id"], kegg_api_base=kegg_api_base, fetch_text=fetch_text)
    if candidates:
        return {
            "state": "disambiguation_required",
            "reason": "The pathway name did not exactly resolve to one KEGG PATHWAY record. Supply pathway_id.",
            "candidates": candidates[:10],
        }
    return {"state": "pathway_not_found", "reason": "No KEGG PATHWAY record resolved the supplied pathway name.", "candidates": []}
