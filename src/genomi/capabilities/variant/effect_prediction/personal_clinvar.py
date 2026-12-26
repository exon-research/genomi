"""Match prediction rows to verified, allele-specific ClinVar records."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ....active_genome_index.reader import ActiveGenomeIndexReader
from ....active_genome_index.snv_observations import canonical_nuclear_chrom
from ....capabilities.rare_variants.observed_variants import (
    CONFLICTING,
    CONFLICTING_WITH_PATHOGENIC,
    UNCERTAIN,
    classification as clinvar_classification_class,
    clinvar_reported_frequencies,
)
from ....evidence.store.clinvar_files import match_release, output_lock
from ....evidence.store.clinvar_release import installed_release
from ....evidence.store.sample_scope import SampleEvidenceScope
from ....runtime.libraries import manager

JsonObject = dict[str, Any]
Allele = tuple[str, int, str, str]


def load_index(
    reader: ActiveGenomeIndexReader, matches: Path | None, build: str,
) -> tuple[dict[Allele, JsonObject], str, str | None]:
    if matches is None or not matches.is_file():
        return {}, "not_materialized", None
    scope = SampleEvidenceScope(reader.agi_path, reader.verified_snapshot_id)
    grouped: dict[Allele, dict[str, JsonObject]] = {}
    try:
        with output_lock(matches):
            current, _, digest = match_release(
                matches, scope, build, installed=installed_release(build), digest=manager.installed_clinvar_digest(build),
            )
            if not current:
                return {}, "stale_or_unverified", None
            with matches.open(encoding="utf-8") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    record = json.loads(line)["clinvar"]
                    chrom = canonical_nuclear_chrom(str(record["chrom"]))
                    if not chrom:
                        continue
                    key = (chrom, int(record["pos"]), record["ref"].upper(), record["alt"].upper())
                    grouped.setdefault(key, {})[json.dumps(record, sort_keys=True)] = record
        return {key: _evidence([rows[k] for k in sorted(rows)]) for key, rows in grouped.items()}, "attached", digest
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, "unreadable", None


def _evidence(records: list[JsonObject]) -> JsonObject:
    rows = [
        {
            "clinvar_id": cv.get("clinvar_id"),
            "clinical_significance": cv.get("clinical_significance"),
            "classification_class": clinvar_classification_class(cv),
            "review_status": cv.get("review_status"),
            "conditions": cv.get("conditions"),
            "genes": cv.get("gene_info"),
        }
        for cv in records
    ]
    result = rows[0] if len(rows) == 1 else {"records": rows}
    result["reported_frequencies"] = clinvar_reported_frequencies(records)
    return result


def passes_filter(cv: JsonObject | None, clinvar_filter: str) -> bool:
    if clinvar_filter == "unclassified_only":
        return cv is None
    if clinvar_filter == "matched_only":
        return cv is not None
    if clinvar_filter == "vus_or_conflicting":
        classes = {UNCERTAIN, CONFLICTING, CONFLICTING_WITH_PATHOGENIC}
        return cv is not None and any(row["classification_class"] in classes for row in cv.get("records", [cv]))
    return True
