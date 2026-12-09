"""Dashboard rows for the curated health-marker screen.

One row per curated marker. Each row carries what the genome shows at the
marker and, where a genotype was read, the cited effect record, so a row can be
rendered without a second lookup. Domain-level facts (the APOE diplotype, the
lab measurements that show whether an effect is being expressed) are repeated
on the rows of their domain.
"""

from __future__ import annotations

from typing import Any

JsonObject = dict[str, Any]

HEALTH_MARKER_ROW_FIELDS: tuple[str, ...] = (
    "domainId",
    "condition",
    "gene",
    "rsid",
    "alleleName",
    "callState",
    "genotype",
    "effectAllele",
    "effectAlleleCopies",
    "haplotype",
    "effect",
    "caveats",
    "evidenceTier",
    "sources",
    "measurements",
)


def health_marker_rows_from_scan(raw: JsonObject) -> list[JsonObject] | None:
    """Rows from a ``health_markers.scan_markers`` result, or None for another shape."""

    calls = raw.get("marker_calls")
    if not isinstance(calls, list):
        return None
    evidence_by_rsid = {
        record.get("rsid"): record for record in raw.get("marker_evidence") or [] if isinstance(record, dict)
    }
    haplotype_by_domain = {
        call.get("domain_id"): call.get("diplotype")
        for call in raw.get("haplotype_calls") or []
        if isinstance(call, dict) and call.get("diplotype")
    }
    measurements_by_domain: dict[str, list[JsonObject]] = {}
    for measurement in raw.get("clinical_measurements") or []:
        if isinstance(measurement, dict) and measurement.get("label"):
            measurements_by_domain.setdefault(measurement.get("domain_id"), []).append(
                _without_empty({"label": measurement["label"], "loinc": measurement.get("loinc")})
            )

    rows: list[JsonObject] = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        evidence = evidence_by_rsid.get(call.get("rsid")) or {}
        domain_id = call.get("domain_id")
        rows.append(
            _without_empty(
                {
                    "domainId": domain_id,
                    "condition": call.get("condition"),
                    "gene": call.get("gene"),
                    "rsid": call.get("rsid"),
                    "alleleName": call.get("allele_name"),
                    "callState": call.get("call_state"),
                    "genotype": call.get("observed_genotype"),
                    "effectAllele": call.get("effect_allele"),
                    "effectAlleleCopies": call.get("effect_allele_copies"),
                    "haplotype": haplotype_by_domain.get(domain_id),
                    "effect": evidence.get("established_effect"),
                    "caveats": evidence.get("established_caveats"),
                    "evidenceTier": evidence.get("evidence_tier"),
                    "sources": [
                        _without_empty({"source": source.get("source"), "url": source.get("url")})
                        for source in evidence.get("sources") or []
                        if isinstance(source, dict)
                    ],
                    "measurements": measurements_by_domain.get(domain_id),
                }
            )
        )
    return rows


def normalize_dashboard_health_marker_row(raw: Any) -> JsonObject | None:
    """A row already in the dashboard's own shape, limited to the fields it renders."""

    if not isinstance(raw, dict):
        return None
    return _without_empty({key: raw.get(key) for key in HEALTH_MARKER_ROW_FIELDS}) or None


def _without_empty(row: JsonObject) -> JsonObject:
    # Zero copies of the effect allele is a result, so only absent values are dropped.
    return {key: value for key, value in row.items() if value not in (None, "", [], {})}
