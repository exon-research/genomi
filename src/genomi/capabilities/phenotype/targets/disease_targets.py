from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Iterable
from typing import Any

from ....runtime.parameters.evidence import TRAIT_QUERY_LIMIT
from ....evidence.candidate_evidence import EXACT_TRAIT_MATCH, NEARBY_TRAIT_MATCH
from ....runtime.http_json import post_graphql as _fetch_opentargets_graphql
from ....retrieval import semantic as retrieval_semantic
from ....retrieval import trait_terms

from ._base import (
    CLINICAL_STAGE_RANK,
    OPENTARGETS_DISEASE_SEARCH_LIMIT,
    OPENTARGETS_GRAPHQL_API_URL,
    _as_list,
    _clean_text,
    _clinical_stage_rank,
    _dedupe,
    _dedupe_dicts,
    _dedupe_records,
    _first_semantic_text,
    _normalize_gene,
    _normalize_genes,
    _normalize_terms,
    _record_digest,
)


def retrieve_disease_clinical_drug_targets(
    *,
    disease: str | None = None,
    disease_id: str | None = None,
    genes: Iterable[str] | None = None,
    mode: str = "records",
    minimum_clinical_stage: str = "PHASE_2",
    api_url: str = OPENTARGETS_GRAPHQL_API_URL,
    fetch_opentargets_graphql: Any | None = None,
    limit: int = 25,
    semantic_context: object = None,
    _resolved_hit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    semantic = retrieval_semantic.parse_semantic_context(semantic_context)
    disease_label = _clean_text(disease)
    efo_id = _clean_text(disease_id)
    candidate_genes = _normalize_genes(genes or [])
    if not disease_label:
        disease_label = _first_semantic_text(semantic, "disease", "condition", "trait_or_condition", "phenotype")
    if not disease_label and not efo_id:
        raise ValueError("phenotype.retrieve_disease_drug_targets requires disease or disease_id")
    if _clean_text(minimum_clinical_stage) and not _clinical_stage_rank(minimum_clinical_stage):
        raise ValueError(f"minimum_clinical_stage must be one of {', '.join(CLINICAL_STAGE_RANK)}")
    disease_queries = _semantic_disease_queries(semantic, disease_label)
    mode = _normalize_retrieval_mode(mode)
    if mode == "gene_membership" and not candidate_genes:
        raise ValueError("phenotype.retrieve_disease_drug_targets mode='gene_membership' requires genes")
    fetch = fetch_opentargets_graphql or (lambda query, variables: _fetch_opentargets_graphql(api_url, query, variables))
    search_errors: list[str] = []
    try:
        # Only a source search hit can supply a missing detail label, never a caller's wording.
        if _resolved_hit is not None:
            hit = _resolved_hit
        elif efo_id:
            hit = {"id": efo_id, "score": None}
        else:
            hits = _first_disease_hits(fetch, disease_queries, limit=OPENTARGETS_DISEASE_SEARCH_LIMIT, errors=search_errors)
            hit = hits[0] if hits else None
        retrieval = None
        if hit:
            retrieval = _opentargets_disease_drug_target_records(
                fetch,
                disease_id=hit["id"],
                disease_name=_clean_text(hit.get("name")),
                candidate_genes=candidate_genes,
                minimum_clinical_stage=minimum_clinical_stage,
            )
            if retrieval is None and not efo_id:
                raise ValueError("Open Targets search hit has no disease details")
        if retrieval is None:
            response = _disease_drug_target_response(
                disease=disease_label,
                disease_id=efo_id,
                candidate_genes=candidate_genes,
                minimum_clinical_stage=minimum_clinical_stage,
                mode=mode,
                status="disease_not_found",
                coverage_state="in_scope_empty",
                disease_hits=[],
                source_records=[],
                targets=[],
                gene_membership=[],
                source_coverage={
                    "sources_consulted_and_empty": [
                        "Open Targets Platform disease lookup" if efo_id else "Open Targets Platform disease search"
                    ],
                    "sources_consulted_but_unavailable": [],
                    "sources_not_integrated": ["DrugBank direct licensed target table", "ChEMBL direct REST mechanism table"],
                },
            )
            if semantic.has_hints:
                response["semantic_context"] = _disease_drug_target_semantic_usage(semantic, [], "", candidate_genes)
            return response
        resolved = {key: hit[key] for key in ("id", "score", "trait_match") if key in hit}
        resolved["name"] = hit.get("name") or retrieval["disease_name"]
        source_records = retrieval["source_records"]
        return_limit = max(1, int(limit or 25))
        # Every record is read so the strongest clinical stages lead; `limit`
        # then bounds the targets and the records delivered.
        all_targets = _group_disease_drug_targets(source_records, candidate_genes=candidate_genes)
        targets = all_targets[:return_limit]
        if not targets and search_errors:
            raise ValueError("; ".join(search_errors))
        source_records = _records_in_target_order(source_records, all_targets)
        gene_membership = _gene_membership_rows(candidate_genes, source_records) if mode == "gene_membership" else []
        status = "completed" if targets else "no_clinical_drug_targets"
        coverage_state = "data_returned" if targets else "in_scope_empty"
        consulted_empty = [] if targets else ["Open Targets Platform disease drug and clinical candidates"]
        response = _disease_drug_target_response(
            disease=disease_label,
            disease_id=hit["id"],
            candidate_genes=candidate_genes,
            minimum_clinical_stage=minimum_clinical_stage,
            mode=mode,
            status=status,
            coverage_state=coverage_state,
            disease_hits=[resolved],
            source_records=source_records[:return_limit],
            targets=targets,
            gene_membership=gene_membership,
            source_coverage={
                "sources_consulted_and_empty": consulted_empty,
                "sources_consulted_but_unavailable": [
                    {"source": "Open Targets Platform disease search", "error": error} for error in search_errors
                ],
                "sources_not_integrated": ["DrugBank direct licensed target table", "ChEMBL direct REST mechanism table"],
            },
            raw_candidate_count=int(retrieval["clinical_candidate_count"] or 0),
            targets_available=len(all_targets),
            source_records_available=len(source_records),
        )
        if semantic.has_hints:
            response["query"]["semantic_disease_queries"] = disease_queries
            response["semantic_context"] = _disease_drug_target_semantic_usage(
                semantic, source_records, resolved["name"], candidate_genes,
            )
        return response
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError) as exc:
        response = _disease_drug_target_response(
            disease=disease_label,
            disease_id=efo_id,
            candidate_genes=candidate_genes,
            minimum_clinical_stage=minimum_clinical_stage,
            mode=mode,
            status="source_unavailable",
            coverage_state="out_of_scope_for_input",
            disease_hits=[],
            source_records=[],
            targets=[],
            gene_membership=[],
            source_coverage={
                "sources_consulted_and_empty": [],
                "sources_consulted_but_unavailable": [{"source": "Open Targets Platform disease drug and clinical candidates", "error": str(exc)}],
                "sources_not_integrated": ["DrugBank direct licensed target table", "ChEMBL direct REST mechanism table"],
            },
        )
        if semantic.has_hints:
            response["semantic_context"] = _disease_drug_target_semantic_usage(semantic, [], "", candidate_genes)
        return response


def _opentargets_disease_search(fetch: Any, query_text: str, *, limit: int) -> list[dict[str, Any]]:
    payload = fetch(
        """
        query DiseaseSearch($query: String!, $size: Int!) {
          search(queryString: $query, entityNames: ["disease"], page: {index: 0, size: $size}) {
            hits { id name entity score }
          }
        }
        """,
        {"query": query_text, "size": max(1, int(limit or OPENTARGETS_DISEASE_SEARCH_LIMIT))},
    )
    hits = payload["data"]["search"]["hits"]
    if not isinstance(hits, list):
        raise ValueError("Invalid Open Targets disease search hits")
    return hits


def resolve_trait_entries(
    fetch: Any, query_text: str, *, limit: int, errors: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Open Targets entries for a trait or disease, the entries that name it first.

    Search ranks narrower entries above the trait itself for short lab wording
    ("LDL cholesterol" returns LDL subfraction measurements first), so the
    spelled-out form is searched as well and every hit says whether it names
    the queried trait or a nearby one.
    """

    hits: list[dict[str, Any]] = []
    failures: list[str] = []
    for text in dict.fromkeys(filter(None, (query_text, trait_terms.spelled_out_trait(query_text)))):
        try:
            entries = _opentargets_disease_search(fetch, text, limit=limit)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            failures.append(str(exc) or type(exc).__name__)
            continue
        for entry in entries:
            identifier = _clean_text(entry.get("id")) if isinstance(entry, dict) else ""
            name = _clean_text(entry.get("name")) if isinstance(entry, dict) else ""
            if not identifier or not name:
                failures.append(f"Invalid Open Targets search hit: {identifier or 'missing id'}")
                continue
            hits.append({"id": identifier, "name": name, "entity": _clean_text(entry.get("entity")), "score": entry.get("score")})
    if failures and not hits:
        raise ValueError("; ".join(failures))
    if errors is not None:
        errors.extend(failures)
    hits = _dedupe_dicts(hits, key_fields=("id",))
    for hit in hits:
        hit["trait_match"] = (
            EXACT_TRAIT_MATCH if trait_terms.names_same_trait(query_text, hit["name"]) else NEARBY_TRAIT_MATCH
        )
    return sorted(hits, key=lambda hit: hit["trait_match"] != EXACT_TRAIT_MATCH)


def _first_disease_hits(fetch: Any, queries: Iterable[str], *, limit: int, errors: list[str]) -> list[dict[str, Any]]:
    for query in queries:
        hits = resolve_trait_entries(fetch, query, limit=limit, errors=errors)
        if hits:
            return hits
    return []


def _semantic_disease_queries(semantic: retrieval_semantic.SemanticContext, disease: str) -> list[str]:
    queries = retrieval_semantic.query_texts(
        semantic,
        raw_query=disease,
        entity_types=("disease", "condition", "trait_or_condition", "phenotype"),
        max_terms=TRAIT_QUERY_LIMIT.value(),
    )
    return [_clean_text(query) for query in queries if _clean_text(query)] or [disease]


def _semantic_drug_target_fields(semantic: retrieval_semantic.SemanticContext) -> dict[str, str]:
    return {
        "drug": _first_semantic_text(semantic, "drug", "medication"),
        "drug_class": _first_semantic_text(semantic, "drug_class", "medication_class"),
        "indication": _first_semantic_text(semantic, "indication", "condition", "disease", "phenotype", "trait_or_condition"),
        "mechanism": _first_semantic_text(semantic, "mechanism", "target_relationship", "drug_target"),
    }


def _record_context_values(records: Iterable[dict[str, Any]]) -> list[str]:
    values: list[str] = []
    for record in records:
        for key in ("drugs", "drug_classes", "indications", "mechanisms", "genes"):
            values.extend(str(item) for item in (record.get(key) or []) if str(item or "").strip())
    return _normalize_terms(values)


def _disease_drug_target_semantic_usage(
    semantic: retrieval_semantic.SemanticContext,
    records: Iterable[dict[str, Any]],
    disease: str,
    genes: Iterable[str],
) -> dict[str, Any]:
    return retrieval_semantic.term_usage_payload(
        semantic,
        term_matches=retrieval_semantic.matched_terms(
            semantic,
            [
                *_normalize_terms(
                    record[key] for record in records for key in ("drug", "indication", "mechanism", "gene") if record.get(key)
                ),
                disease,
            ],
            match_type="matched_open_targets_disease_or_drug_target_record",
            source="Open Targets Platform",
        ),
        streams=retrieval_semantic.retrieval_streams(
            raw_query=semantic.raw_query,
            host_terms=retrieval_semantic.search_terms(semantic),
            exact_ids=genes,
            source_native_filters=[disease],
        ),
    )


def disease_rows(disease: object, disease_id: str, field: str) -> list[dict[str, Any]]:
    """Both Open Targets queries must return rows for the requested disease."""
    if not isinstance(disease, dict) or disease.get("id", disease_id) != disease_id:
        raise ValueError("Invalid Open Targets disease identity")
    rows = disease[field]["rows"]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"Invalid Open Targets {field} rows")
    return rows


def _opentargets_disease_drug_target_records(
    fetch: Any,
    *,
    disease_id: str,
    disease_name: str,
    candidate_genes: list[str],
    minimum_clinical_stage: str,
) -> dict[str, Any] | None:
    payload = fetch(
        """
        query DiseaseClinicalDrugTargets($diseaseId: String!) {
          disease(efoId: $diseaseId) {
            id
            name
            drugAndClinicalCandidates {
              count
              rows {
                id
                maxClinicalStage
                drug {
                  id
                  name
                  drugType
                  maximumClinicalStage
                  mechanismsOfAction {
                    rows {
                      mechanismOfAction
                      actionType
                      targetName
                      targets { id approvedSymbol approvedName }
                      references { source ids urls }
                    }
                  }
                }
                clinicalReports {
                  source
                  clinicalStage
                  phaseFromSource
                  trialPhase
                  trialOverallStatus
                  url
                  title
                }
              }
            }
          }
        }
        """,
        {"diseaseId": disease_id},
    )
    disease = payload["data"]["disease"]
    if disease is None:
        return None
    rows = disease_rows(disease, disease_id, "drugAndClinicalCandidates")
    disease_label = _clean_text(disease.get("name")) or disease_name
    candidates = disease["drugAndClinicalCandidates"]
    count = candidates.get("count", len(rows))
    if type(count) is not int or count != len(rows):
        raise ValueError("Open Targets clinical candidate count disagrees with returned rows")
    records: list[dict[str, Any]] = []
    minimum_rank = _clinical_stage_rank(minimum_clinical_stage)
    for row in rows:
        stage = _clean_text(row.get("maxClinicalStage"))
        if minimum_rank and _clinical_stage_rank(stage) < minimum_rank:
            continue
        drug = row.get("drug") if isinstance(row.get("drug"), dict) else {}
        drug_name = _clean_text((drug or {}).get("name"))
        drug_id = _clean_text((drug or {}).get("id"))
        moa_rows = (((drug or {}).get("mechanismsOfAction") or {}).get("rows") or []) if isinstance(drug, dict) else []
        report = _representative_clinical_report(row.get("clinicalReports") or [])
        for moa in moa_rows:
            if not isinstance(moa, dict):
                continue
            mechanism = _clean_text(moa.get("mechanismOfAction"))
            action_type = _clean_text(moa.get("actionType"))
            target_name = _clean_text(moa.get("targetName"))
            references = _reference_urls(moa.get("references") or [])
            for target in moa.get("targets") or []:
                if not isinstance(target, dict):
                    continue
                symbol = _normalize_gene(target.get("approvedSymbol"))
                if not symbol:
                    continue
                if candidate_genes and symbol not in candidate_genes:
                    continue
                source_text = (
                    f"Open Targets Platform links {drug_name} for {disease_label} to {symbol} "
                    f"via {mechanism or target_name}; stage={stage}; action={action_type}."
                )
                records.append(
                    {
                        "record_id": f"opentargets:clinical-drug-target:{disease_id}:{drug_id}:{symbol}:{_record_digest({'moa': mechanism, 'action': action_type})[:8]}",
                        "source_id": "opentargets",
                        "source_type": "clinical drug target",
                        "source_url": f"https://platform.opentargets.org/disease/{disease_id}/drug",
                        "gene": symbol,
                        "indication": disease_label,
                        "drug": drug_name,
                        "drug_id": drug_id,
                        "drug_type": _clean_text((drug or {}).get("drugType")),
                        "mechanism": mechanism,
                        "action_type": action_type,
                        "target_name": target_name,
                        "max_clinical_stage": stage,
                        "clinical_report": report,
                        "references": references,
                        "finding": source_text,
                        "finding_type": "clinical_drug_target",
                        "verified_fields": {
                            "genes": [symbol],
                            "drugs": [drug_name] if drug_name else [],
                            "indications": [disease_label] if disease_label else [],
                            "mechanisms": [mechanism] if mechanism else [],
                            "target_relationships": ["clinical drug target", action_type, mechanism],
                        },
                        "target": {
                            "ensembl_id": _clean_text(target.get("id")),
                            "approved_name": _clean_text(target.get("approvedName")),
                        },
                    }
                )
    return {
        "disease_name": disease_label,
        "clinical_candidate_count": count,
        "source_records": _dedupe_records(records),
    }


def _group_disease_drug_targets(
    source_records: list[dict[str, Any]],
    *,
    candidate_genes: list[str],
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for record in source_records:
        gene = _normalize_gene(record.get("gene"))
        if not gene:
            continue
        item = grouped.setdefault(
            gene,
            {
                "gene": gene,
                "ensembl_id": _clean_text((record.get("target") or {}).get("ensembl_id")),
                "approved_name": _clean_text((record.get("target") or {}).get("approved_name")),
                "candidate_match": gene in candidate_genes if candidate_genes else None,
                "max_clinical_stage": _clean_text(record.get("max_clinical_stage")),
                "drug_count": 0,
                "mechanism_count": 0,
                "clinical_report_count": 0,
                "source_record_count": 0,
                "drugs": [],
                "mechanisms": [],
            },
        )
        if _clinical_stage_rank(record.get("max_clinical_stage")) > _clinical_stage_rank(item["max_clinical_stage"]):
            item["max_clinical_stage"] = _clean_text(record.get("max_clinical_stage"))
        drug = {
            "drug": _clean_text(record.get("drug")),
            "drug_id": _clean_text(record.get("drug_id")),
            "drug_type": _clean_text(record.get("drug_type")),
            "max_clinical_stage": _clean_text(record.get("max_clinical_stage")),
        }
        if drug["drug"]:
            item["drugs"] = _dedupe_dicts([*item["drugs"], drug], key_fields=("drug_id", "drug"))
        mechanism = {
            "mechanism": _clean_text(record.get("mechanism")),
            "action_type": _clean_text(record.get("action_type")),
            "target_name": _clean_text(record.get("target_name")),
        }
        if mechanism["mechanism"] or mechanism["target_name"]:
            item["mechanisms"] = _dedupe_dicts([*item["mechanisms"], mechanism], key_fields=("mechanism", "action_type", "target_name"))
        if record.get("clinical_report"):
            item["clinical_report_count"] = int(item.get("clinical_report_count") or 0) + 1
        item["source_record_count"] += 1
        item["drug_count"] = len(item["drugs"])
        item["mechanism_count"] = len(item["mechanisms"])
    return sorted(
        grouped.values(),
        key=lambda item: (
            -_clinical_stage_rank(item["max_clinical_stage"]),
            -int(item.get("drug_count") or 0),
            str(item.get("gene") or ""),
        ),
    )


def _records_in_target_order(source_records: list[dict[str, Any]], targets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each target's most advanced record in target order, then each target's next record.

    A `limit` on the records then keeps a record behind every leading target
    instead of spending all of them on the target with the most drugs.
    """

    by_gene: dict[str, list[dict[str, Any]]] = {target["gene"]: [] for target in targets}
    for record in source_records:
        by_gene[record["gene"]].append(record)
    for records in by_gene.values():
        records.sort(key=lambda record: -_clinical_stage_rank(record.get("max_clinical_stage")))
    depth = max((len(records) for records in by_gene.values()), default=0)
    return [records[index] for index in range(depth) for records in by_gene.values() if index < len(records)]


def _gene_membership_rows(candidate_genes: list[str], source_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records_by_gene: dict[str, list[dict[str, Any]]] = {}
    for record in source_records:
        gene = _normalize_gene(record.get("gene"))
        if gene:
            records_by_gene.setdefault(gene, []).append(record)
    rows: list[dict[str, Any]] = []
    for gene in candidate_genes:
        records = records_by_gene.get(gene, [])
        stage = _highest_stage(records)
        rows.append(
            {
                "gene_symbol": gene,
                "is_clinical_target": bool(records),
                "highest_phase": stage,
                "evidence_record_count": len(records),
            }
        )
    return rows


def _highest_stage(records: list[dict[str, Any]]) -> str:
    if not records:
        return ""
    best = max(records, key=lambda record: _clinical_stage_rank(record.get("max_clinical_stage")))
    return _clean_text(best.get("max_clinical_stage"))


def _disease_drug_target_response(
    *,
    disease: str,
    disease_id: str,
    candidate_genes: list[str],
    minimum_clinical_stage: str,
    mode: str,
    status: str,
    coverage_state: str,
    disease_hits: list[dict[str, Any]],
    source_records: list[dict[str, Any]],
    targets: list[dict[str, Any]],
    gene_membership: list[dict[str, Any]] | None = None,
    source_coverage: dict[str, Any],
    raw_candidate_count: int = 0,
    targets_available: int = 0,
    source_records_available: int = 0,
) -> dict[str, Any]:
    return {
        "status": status,
        "mode": mode,
        "coverage_state": coverage_state,
        "agent_decision_required": True,
        "query": {
            "disease": disease,
            "disease_id": disease_id,
            "candidate_genes": candidate_genes,
            "minimum_clinical_stage": minimum_clinical_stage,
            "mode": mode,
        },
        "disease_hits": disease_hits,
        "targets": targets,
        "gene_membership": gene_membership or [],
        "source_records": source_records,
        "coverage": {
            "source": "Open Targets Platform disease drug and clinical candidates",
            "disease_hits": len(disease_hits),
            "raw_clinical_candidate_count": raw_candidate_count,
            "source_record_count": len(source_records),
            "source_records_available": source_records_available,
            "target_count": len(targets),
            "targets_available": targets_available,
            "gene_membership_count": len(gene_membership or []),
        },
        "source_coverage": source_coverage,
        "telemetry": {
            "tool_family": "clinical_drug_target",
            "returned_answer": False,
            "agent_decision_required": True,
            "records_examined": len(source_records),
            "candidate_records_found": len(targets),
        },
    }


def _normalize_retrieval_mode(mode: Any) -> str:
    text = _clean_text(mode or "records").lower().replace("-", "_")
    if text in {"", "records", "record", "targets", "target_records", "standard"}:
        return "records"
    if text == "gene_membership":
        return "gene_membership"
    raise ValueError("mode must be 'records' or 'gene_membership'")


def _representative_clinical_report(reports: Iterable[Any]) -> dict[str, Any] | None:
    normalized = [
        {
            "source": _clean_text(report.get("source")),
            "clinical_stage": _clean_text(report.get("clinicalStage") or report.get("trialPhase") or report.get("phaseFromSource")),
            "status": _clean_text(report.get("trialOverallStatus")),
            "url": _clean_text(report.get("url")),
            "title": _clean_text(report.get("title")),
        }
        for report in reports
        if isinstance(report, dict)
    ]
    if not normalized:
        return None
    return sorted(normalized, key=lambda item: (-_clinical_stage_rank(item.get("clinical_stage")), item.get("source", ""), item.get("title", "")))[0]


def _reference_urls(references: Iterable[Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for reference in references:
        if not isinstance(reference, dict):
            continue
        output.append(
            {
                "source": _clean_text(reference.get("source")),
                "ids": _dedupe([str(item) for item in _as_list(reference.get("ids"))]),
                "urls": _dedupe([str(item) for item in _as_list(reference.get("urls"))]),
            }
        )
    return _dedupe_dicts(output, key_fields=("source", "ids", "urls"))
