from __future__ import annotations

import json

from .positions import reported_missing
from .calls import call_fields, match_results, phenotype_results
from ._common import (
    JsonObject,
    PHARMCAT_HOME_URL,
    _artifact_source_summary,
    _as_dicts,
    _as_list,
    _without_none,
)


def _has_imported_pharmcat_evidence(artifacts: JsonObject) -> bool:
    calls = artifacts.get("calls_only") if isinstance(artifacts.get("calls_only"), dict) else {}
    report = artifacts.get("report_json") if isinstance(artifacts.get("report_json"), dict) else {}
    match = artifacts.get("named_allele_match_json") if isinstance(artifacts.get("named_allele_match_json"), dict) else {}
    phenotype = artifacts.get("phenotype_json") if isinstance(artifacts.get("phenotype_json"), dict) else {}
    return bool(
        (calls.get("available") and calls.get("row_count"))
        or report.get("available")
        or (match.get("available") and match.get("result_count"))
        or (phenotype.get("available") and phenotype.get("gene_report_count"))
    )


def _record_payloads_from_report(report_json: JsonObject, *, captured_by: str = "genomi call pharmacogenomics.run_pharmcat") -> list[JsonObject]:
    recommendations = report_json.get("recommendations", {}).get("records") if isinstance(report_json.get("recommendations"), dict) else []
    payloads = []
    for record in _as_dicts(recommendations):
        calls = _as_dicts(record.get("gene_calls"))
        if not calls:
            continue
        drug = record.get("drug")
        genes = sorted({call["gene"] for call in calls})
        text = _report_finding_text(record)
        if not text:
            continue
        payloads.append(
            {
                "scope": "private",
                "target": {
                    "type": "drug" if drug else "topic",
                    "drug": drug,
                    "gene": ",".join(str(gene) for gene in genes) if genes else None,
                    "topic": " ".join(str(item) for item in [drug, ",".join(genes), record.get("source_group")] if item),
                },
                "source": _without_none({
                    "title": f"PharmCAT {record.get('source_group')} sample recommendation",
                    "url": record.get("source_url") or PHARMCAT_HOME_URL,
                    "type": "sample_pharmacogenomic_recommendation",
                    "artifact": _artifact_source_summary(report_json),
                    "artifact_metadata": report_json.get("metadata") if isinstance(report_json.get("metadata"), dict) else None,
                }),
                "finding": {
                    "type": "pharmcat_sample_pgx_recommendation",
                    "text": text,
                    "summary": text,
                },
                "searched_query": json.dumps({"drug": drug, "genes": genes, "source": "pharmcat_report_json"}, sort_keys=True),
                "captured_by": captured_by,
            }
        )
    return payloads


def _record_payloads_from_match(match_json: JsonObject, *, captured_by: str = "genomi call pharmacogenomics.run_pharmcat") -> list[JsonObject]:
    payloads = []
    for record in _as_dicts(match_json.get("records")):
        gene = str(record.get("gene") or "").strip().upper()
        text = _match_finding_text(record)
        if not gene or not text:
            continue
        payloads.append(
            {
                "scope": "private",
                "target": {"type": "gene", "gene": gene},
                "source": _without_none({
                    "title": "PharmCAT named allele matcher JSON artifact",
                    "url": PHARMCAT_HOME_URL,
                    "type": "sample_pharmacogenomic_call",
                    "artifact": _artifact_source_summary(match_json),
                    "artifact_metadata": match_json.get("metadata") if isinstance(match_json.get("metadata"), dict) else None,
                }),
                "finding": {
                    "type": "pharmcat_sample_pgx_match",
                    "text": text,
                    "summary": text,
                },
                "searched_query": json.dumps({"gene": gene, "source": "pharmcat_match_json"}, sort_keys=True),
                "captured_by": captured_by,
            }
        )
    return payloads


def _record_payloads_from_phenotype(phenotype_json: JsonObject, *, captured_by: str = "genomi call pharmacogenomics.run_pharmcat") -> list[JsonObject]:
    payloads = []
    for record in _as_dicts(phenotype_json.get("records")):
        gene = str(record.get("gene") or "").strip().upper()
        if not _phenotype_record_has_result(record):
            continue
        text = _phenotype_finding_text(record)
        if not gene or not text:
            continue
        payloads.append(
            {
                "scope": "private",
                "target": {"type": "gene", "gene": gene},
                "source": _without_none({
                    "title": "PharmCAT phenotyper JSON artifact",
                    "url": PHARMCAT_HOME_URL,
                    "type": "sample_pharmacogenomic_call",
                    "artifact": _artifact_source_summary(phenotype_json),
                    "artifact_metadata": phenotype_json.get("metadata") if isinstance(phenotype_json.get("metadata"), dict) else None,
                }),
                "finding": {
                    "type": "pharmcat_sample_pgx_phenotype",
                    "text": text,
                    "summary": text,
                },
                "searched_query": json.dumps({"gene": gene, "source": "pharmcat_phenotype_json"}, sort_keys=True),
                "captured_by": captured_by,
            }
        )
    return payloads


def _phenotype_record_has_result(record: JsonObject) -> bool:
    return any(phenotype_results(record, "source_diplotypes")) or any(phenotype_results(record, "recommendation_diplotypes"))


def _report_finding_text(record: JsonObject) -> str:
    pieces = []
    drug = record.get("drug")
    if drug:
        pieces.append(f"PharmCAT recommendation for {drug}")
    for call in _as_dicts(record.get("gene_calls")):
        labels = _diplotype_texts([{**call, "label": call.get("diplotype")}])
        pieces.append(f"{call['gene']} {' '.join(labels)}".strip())
    for key in ("guideline_source", "guideline_id", "population"):
        if record.get(key):
            pieces.append(f"{key.replace('_', ' ')} {record[key]}")
    if record.get("implications"):
        pieces.append("; ".join(str(s) for s in record["implications"]))
    if record.get("recommendation"):
        pieces.append(f"recommendation {record['recommendation']}")
    if record.get("classification"):
        pieces.append(f"classification {record['classification']}")
    return "; ".join(pieces) + "." if pieces else ""


def _match_finding_text(record: JsonObject) -> str:
    matches = match_results(record)
    if not matches:
        return ""
    pieces = []
    gene = record.get("gene")
    if gene:
        pieces.append(f"PharmCAT named allele match for {gene}")
    diplotypes = [str(item.get("name")) for item in matches if item.get("name")]
    if diplotypes:
        pieces.append(f"diplotypes {', '.join(diplotypes)}")
    scores = [str(item.get("score")) for item in matches if item.get("score") is not None]
    if scores:
        pieces.append(f"match scores {', '.join(scores)}")
    if record.get("missing_position_count"):
        pieces.append(f"missing positions {record['missing_position_count']}")
    if record.get("warning_count"):
        pieces.append(f"warnings {record['warning_count']}")
    if record.get("uncallable_haplotype_count"):
        pieces.append(f"uncallable haplotypes {record['uncallable_haplotype_count']}")
    return "; ".join(pieces) + "." if pieces else ""


def _phenotype_finding_text(record: JsonObject) -> str:
    pieces = []
    gene = record.get("gene")
    if gene:
        pieces.append(f"PharmCAT phenotype for {gene}")
    source_labels = _diplotype_texts(list(phenotype_results(record, "source_diplotypes")))
    if source_labels:
        pieces.append(f"source diplotypes {', '.join(source_labels)}")
    recommendation_labels = _diplotype_texts(list(phenotype_results(record, "recommendation_diplotypes")))
    if recommendation_labels:
        pieces.append(f"recommendation diplotypes {', '.join(recommendation_labels)}")
    if record.get("call_source"):
        pieces.append(f"call source {record['call_source']}")
    if record.get("message_count"):
        pieces.append(f"messages {record['message_count']}")
    return "; ".join(pieces) + "." if pieces else ""


def _diplotype_texts(value: object) -> list[str]:
    texts = []
    for item in _as_dicts(value):
        parts = []
        if item.get("label"):
            parts.append(str(item["label"]))
        phenotypes = [str(phenotype) for phenotype in _as_list(item.get("phenotypes")) if phenotype]
        if phenotypes:
            parts.append(f"phenotype {'/'.join(phenotypes)}")
        if item.get("activity_score") is not None:
            parts.append(f"activity score {item['activity_score']}")
        if item.get("match_score") is not None:
            parts.append(f"match score {item['match_score']}")
        if parts:
            texts.append(" ".join(parts))
    return texts


def _readiness(returncode: int, artifacts: JsonObject, matrix: JsonObject) -> JsonObject:
    calls = artifacts.get("calls_only") or {}
    match = artifacts.get("named_allele_match_json") or {}
    phenotype = artifacts.get("phenotype_json") or {}
    has_calls = bool(calls.get("available") and calls.get("row_count"))
    has_match = bool(match.get("available") and match.get("result_count"))
    has_phenotype = bool(phenotype.get("available") and phenotype.get("gene_report_count"))
    has_report = bool((artifacts.get("report_json") or {}).get("available")) or any(
        item.get("artifact_type") == "report_html" and item.get("size_bytes")
        for item in artifacts.get("files") or []
    )
    missing_count, position_sources = reported_missing(artifacts)
    requirements = [
        "Confirm VCF build, normalization, included PGx positions, sample identity, and clinical context before medication decisions.",
    ]
    if missing_count:
        requirements.append("Review PharmCAT missing PGx positions before treating broad PGx output as coverage-sufficient for the selected question.")
    elif missing_count is None:
        requirements.append("Missing PGx positions could not be counted from these outputs. Verify coverage for the selected question.")
    if returncode == 0 and not has_report and (has_calls or has_match or has_phenotype):
        requirements.append("Use report JSON or report HTML for drug recommendation text when medication-specific guidance is needed.")
    personal_support = "needs_more_evidence"
    if matrix["ambiguous_genes"]:
        requirements.append("Resolve alternative sample calls before using a particular diplotype or phenotype.")
    resolved = [row for row in matrix["rows"] if row["sample_relevance"]["state"] == "sample_target_observed"]
    if returncode == 0 and has_report and any(row.get("annotation") for row in resolved):
        personal_support = "pharmcat_report_available"
    elif returncode == 0 and resolved:
        personal_support = "pharmcat_sample_call_available"
    return {
        "status": "pharmcat_completed" if returncode == 0 else "pharmcat_failed",
        "has_calls_only_tsv": bool(calls.get("available")),
        "has_named_allele_match_json": bool(match.get("available")),
        "has_phenotype_json": bool(phenotype.get("available")),
        "has_parsed_gene_calls": has_calls,
        "has_parsed_match_records": has_match,
        "has_parsed_phenotype_records": has_phenotype,
        "has_report_artifact": has_report,
        "missing_pgx_position_count": missing_count,
        "missing_position_sources": position_sources,
        "personal_statement_support": personal_support,
        "requires_before_personal_actionability": requirements,
    }


def _record_payloads_from_calls(calls: JsonObject, *, captured_by: str = "genomi call pharmacogenomics.run_pharmcat") -> list[JsonObject]:
    payloads = []
    rows = calls.get("rows") or []
    for row in rows:
        if not isinstance(row, dict):
            continue
        gene = str(row.get("Gene") or row.get("gene") or "").strip().upper()
        if not gene:
            continue
        diplotype, phenotype, activity = call_fields(row)
        if not (diplotype or phenotype or activity is not None):
            continue
        text = _call_finding_text(gene=gene, diplotype=diplotype, phenotype=phenotype, activity=activity)
        payloads.append(
            {
                "scope": "private",
                "target": {"type": "gene", "gene": gene},
                "source": _without_none({
                    "title": "PharmCAT sample PGx call artifact",
                    "url": PHARMCAT_HOME_URL,
                    "type": "sample_pharmacogenomic_call",
                    "artifact": _artifact_source_summary(calls),
                }),
                "finding": {
                    "type": "pharmcat_sample_pgx_call",
                    "text": text,
                    "summary": text,
                },
                "searched_query": json.dumps({"gene": gene, "source": "pharmcat_calls_only_tsv"}, sort_keys=True),
                "captured_by": captured_by,
            }
        )
    return payloads


def _call_finding_text(*, gene: str, diplotype: object, phenotype: object, activity: object) -> str:
    pieces = [f"PharmCAT call for {gene}"]
    if diplotype:
        pieces.append(f"diplotype {diplotype}")
    if phenotype:
        pieces.append(f"phenotype {phenotype}")
    if activity is not None:
        pieces.append(f"activity score {activity}")
    return "; ".join(pieces) + "."
