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
    if operation in {"variant.gather_allele_context", "variant.gather_gene_context"}:
        _project_sample_matches(body)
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


def _project_sample_matches(body: JsonObject) -> None:
    """Keep raw call fields once under their provenance, even for INFO-heavy VCFs."""
    for key in ("sample_matches", "sample_observation"):
        matches = body.get(key)
        if not isinstance(matches, dict) or not matches.get("records"):
            continue
        rows = []
        for item in matches["records"]:
            sample = dict(item.get("sample_variant") or {})
            provenance = item.get("match_provenance") or {}
            for source in ("agi_record", "source_record"):
                for field, value in (provenance.get(source) or {}).items():
                    name = f"{source}_{field}"
                    if sample.get(name) == value:
                        sample.pop(name, None)
            rows.append({**item, "sample_variant": sample})
        body[key] = {**matches, "records": rows}
    private = body.get("private_sample_context")
    if isinstance(private, dict):
        projected = dict(private)
        for key, item in private.items():
            if not isinstance(item, dict):
                continue
            # A singleton row under latest/best is already the complete list.
            selected = item.get("latest") or item.get("best")
            if selected and item.get("records") == [selected]:
                projected[key] = {k: v for k, v in item.items() if k != "records"}
        body["private_sample_context"] = projected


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
