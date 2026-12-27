"""Turn the same parsed results into sample rows, review inputs and private findings."""

from __future__ import annotations

from ._common import JsonObject
from .matrix import build_medication_review_targets, build_sample_pgx_matrix
from .record_payloads import (
    _readiness,
    _record_payloads_from_calls,
    _record_payloads_from_match,
    _record_payloads_from_phenotype,
    _record_payloads_from_report,
)


def project(artifacts: JsonObject, *, status: str, captured_by: str) -> JsonObject:
    matrix = build_sample_pgx_matrix(artifacts)
    uncertain = set(matrix["ambiguous_genes"])
    payloads = []
    if status == "completed":
        for key, reader in (
            ("calls_only", _record_payloads_from_calls),
            ("named_allele_match_json", _record_payloads_from_match),
            ("phenotype_json", _record_payloads_from_phenotype),
            ("report_json", _record_payloads_from_report),
        ):
            for item in reader(artifacts.get(key) or {}, captured_by=captured_by):
                genes = {s.strip().upper() for s in item["target"]["gene"].split(",")}
                if not genes.intersection(uncertain):
                    payloads.append(item)
    return {
        "sample_pgx_matrix": matrix,
        "medication_review_targets": build_medication_review_targets(matrix),
        "record_research_payloads": payloads,
        "interpretation_readiness": _readiness(0 if status == "completed" else 1, artifacts, matrix),
    }
