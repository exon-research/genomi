"""Lossless references for repeated evidence in host-facing results."""

from typing import Any

JsonObject = dict[str, Any]


def project_evidence(operation: str, result: JsonObject) -> JsonObject:
    body = {key: value for key, value in result.items() if key != "evidence_envelope"}
    if operation == "research.build_target_packet" and isinstance(
        body.get("source_catalog"), dict
    ):
        catalog = body["source_catalog"]
        body["source_catalog"] = {
            "summary": catalog.get("summary"),
            "sources": [
                {
                    k: row[k]
                    for k in ("source_id", "title", "best_for", "genomi_operations")
                    if k in row
                }
                for row in catalog.get("sources", [])
            ],
        }
    if operation == "variant.resolve" and isinstance(body.get("sample_context"), dict):
        sample = body["sample_context"]
        if isinstance(sample.get("matches"), list):
            body["sample_context"] = {
                **sample,
                "matches": [_variant(row) for row in sample["matches"]],
            }
    if operation.startswith("active_genome_index.classify_") and isinstance(
        body.get("matched_records"), list
    ):
        body["matched_records"] = [_variant(row) for row in body["matched_records"]]
    if operation.startswith("functional_genomics.") and isinstance(
        body.get("source_records"), list
    ):
        _unique_sources(body)
    normalization = body.get("phenotype_normalization")
    if isinstance(normalization, dict) and body.get(
        "source_review_plan"
    ) == normalization.get("source_review_plan"):
        body["phenotype_normalization"] = {
            k: v for k, v in normalization.items() if k != "source_review_plan"
        }
    if operation == "gwas.compare_variant_associations" and body.get(
        "ranked_associations"
    ):
        first = body["ranked_associations"][0]
        if first == body.get("top_association"):
            body.pop("top_association")
        if first.get("record_research_payload") == body.get(
            "top_record_research_payload"
        ):
            body.pop("top_record_research_payload", None)
    return body


def _variant(row: JsonObject) -> JsonObject:
    # Preserve all decoded genotype, quality, sample, locus and provenance fields.
    skip = {"offset", "line_length"}
    for key in ("sample", "info", "format"):
        if row.get(key) is not None:
            skip.add(key + "_raw")
    if row.get("sample_slug") == row.get("agi_id"):
        skip.add("sample_slug")
    return {
        k: v for k, v in row.items() if k not in skip and v not in (None, "", [], {})
    }


def _unique_sources(body: JsonObject) -> None:
    records = body["source_records"]
    by_id = {row.get("record_id"): row for row in records}
    if len(by_id) != len(records) or not all(by_id):
        return
    for group in ("verified_source_records", "direct_perturbation_source_records"):
        rows = body.get(group)
        if isinstance(rows, list) and all(
            by_id.get(row.get("record_id")) == row for row in rows
        ):
            del body[group]
            body[group.removesuffix("s") + "_ids"] = [row["record_id"] for row in rows]
    projected = []
    for record in records:
        row = dict(record)
        verification = row.get("verification")
        if isinstance(verification, dict):
            row["verification"] = {
                key: value
                for key, value in verification.items()
                if key not in ("verified_fields", "support_spans")
                or value != row.get(key)
            }
        projected.append(row)
    body["source_records"] = projected
