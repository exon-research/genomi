from __future__ import annotations

import sqlite3
from functools import partial
from pathlib import Path

from ....evidence.store.research_scope import latest_findings
from ...research import intent_research
from ._common import JsonObject, _compact_selected_fields, _dedupe, _gene_symbols, _normalize_gene
from .record_research import _record_research_payload_role


def _review_priority(record: JsonObject) -> int:
    return int(_record_research_payload_role(record) != "context_only")


def _finding_priority(
    scope: str, finding_type: str | None, source_type: str | None, gene: str | None, *, selected_gene: str | None,
) -> int | None:
    role = _record_research_payload_role({"store": scope, "finding": {"type": finding_type}, "source": {"type": source_type}})
    # A drug-only guideline still describes the drug. A sample finding
    # needs a reported gene binding to support a gene-specific review.
    if selected_gene and (gene or role == "sample_pgx_evidence") and selected_gene not in _gene_symbols(gene):
        return None
    return int(role != "context_only")


def _stored_research_context(
    *,
    db: str | Path | None,
    shared_db: str | Path | None,
    research_agi_id: str | None = None,
    public_only: bool = False,
    drug: str | None,
    gene: str | None,
    genes: list[str] | None,
    rsid: str | None,
    genome_build: str,
    include_stored_research: bool,
    limit: int,
) -> JsonObject:
    if not include_stored_research:
        return {"status": "disabled", "query_count": 0, "record_count": 0, "records": []}
    targets = _stored_research_targets(drug=drug, gene=gene, genes=genes, rsid=rsid, genome_build=genome_build)
    stores = _stored_research_stores(db=db, shared_db=shared_db)
    if not stores:
        return {
            "status": "no_evidence_store_selected",
            "query_count": len(targets),
            "record_count": 0,
            "records": [],
            "traceability": {"stores": []},
        }
    records: list[JsonObject] = []
    queries: list[JsonObject] = []
    warnings: list[JsonObject] = []
    # Fetch one extra authorized row so an exact fit can be distinguished
    # from an incomplete review. Each query orders useful records first.
    capacity = max(1, min(limit, 25))
    priority = partial(_finding_priority, selected_gene=_normalize_gene(gene))
    for store in stores:
        for target in targets:
            query = {"store": store["scope"], **target}
            try:
                result = intent_research.query_reviewed_research(
                    store["path"],
                    target["target_type"],
                    drug=target.get("drug"),
                    gene=target.get("gene"),
                    topic=target.get("topic"),
                    genome_build=target.get("genome_build") or genome_build,
                    limit=capacity + 1,
                    priority=priority,
                    research_agi_id=research_agi_id if store["scope"] == "private" else None,
                    scope="shared" if public_only or store["scope"] == "shared" else None,
                )
            except (OSError, ValueError, sqlite3.Error) as exc:
                warnings.append({"store": store["scope"], "target": target, "message": str(exc)})
                continue
            queries.append({**query, "count": int(result.get("count") or 0)})
            records.extend(result.get("records") or [])
    records = [
        compact
        for record in latest_findings(records)
        if (compact := _compact_stored_research_record(record))
    ]
    # A later store or target can contribute evidence after an earlier one
    # returned only examples. Keep those examples when the review has room.
    records.sort(key=_review_priority, reverse=True)
    # A copy of a public note in both stores is still one record.
    limited = len(records) > capacity
    records = records[:capacity]
    if warnings:
        status = "query_failed" if not queries else "partial_query_failure"
    elif limited:
        status = "limit_reached"
    else:
        status = "completed" if records else "no_stored_pgx_research"
    return {
        "status": status,
        **({"limited": True} if limited else {}),
        "query_count": len(queries),
        "record_count": len(records),
        "queries": queries,
        "records": records,
        "warnings": warnings,
        "traceability": {
            "stores": [store["scope"] for store in stores],
            "targets": targets,
        },
    }


def _stored_research_stores(*, db: str | Path | None, shared_db: str | Path | None) -> list[JsonObject]:
    stores = []
    seen: set[str] = set()
    for scope, path in (("private", db), ("shared", shared_db)):
        if not path:
            continue
        expanded = Path(path).expanduser()
        if not expanded.is_file():
            continue
        key = str(expanded.resolve(strict=False))
        if key in seen:
            continue
        seen.add(key)
        stores.append({"scope": scope, "path": expanded})
    return stores


def _stored_research_targets(*, drug: str | None, gene: str | None, genes: list[str] | None, rsid: str | None, genome_build: str) -> list[JsonObject]:
    targets: list[JsonObject] = []
    if drug:
        targets.append({"target_type": "drug", "drug": drug, "genome_build": genome_build})
    normalized_genes = _dedupe([item for item in [_normalize_gene(gene), *[_normalize_gene(item) for item in genes or []]] if item])
    for target_gene in normalized_genes:
        targets.append({"target_type": "gene", "gene": target_gene, "genome_build": genome_build})
    topic_parts = [value for value in (drug, gene, rsid, "pharmacogenomic") if value]
    if len(topic_parts) > 1:
        targets.append({"target_type": "topic", "topic": " ".join(topic_parts), "genome_build": genome_build})
    return targets


def _compact_stored_research_record(record: JsonObject) -> JsonObject:
    finding = record.get("finding") if isinstance(record.get("finding"), dict) else {}
    source = record.get("source") if isinstance(record.get("source"), dict) else {}
    target = record.get("target") if isinstance(record.get("target"), dict) else {}
    text = finding.get("text") or finding.get("summary")
    if not text:
        return {}
    return {
        "store": record["scope"],
        "target": _compact_selected_fields(target, ("type", "drug", "gene", "topic", "genome_build")),
        "source": _compact_selected_fields(
            source,
            ("title", "url", "type", "accessed_at", "published_at", "artifact", "artifact_metadata"),
        ),
        "finding": _compact_selected_fields(finding, ("type", "text", "summary")),
        "captured_by": record.get("captured_by"),
        "captured_at": record.get("captured_at"),
    }
