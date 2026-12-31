"""Page a genome's ClinVar matches before any candidate grouping or prioritization."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from ...clinvar_match_model import MATCH_BASIS_TRIMMED_SAMPLE
from ...evidence.envelope import SCOPED_ANSWER_ONLY, empty_consulted_scope, evidence_present
from ...evidence.genes import reported_genes
from ...evidence.store.candidate_calls import sample_identifiers
from ...evidence.store.clinvar_files import match_manifest, output_lock
from ...evidence.store.clinvar_records import (
    COMPACT_INFO_FIELDS,
    has_sites_only_source,
    imported_clinvar_release,
    iter_clinvar_matches,
    project_info,
)
from ...evidence.store.constants import CLINVAR_MATCH_RULE_SET_VERSION, CLINVAR_TRIMMED_QUERY_VERSION
from ...evidence.store.helpers import _clinvar_rsids, _gene_symbols
from ...runtime.row_export import RowWriter
from .carried_classifications import variation_link
from .static_annotation.cache import library_name_for_clinvar

JsonObject = dict[str, Any]
OPERATION = "clinvar.query_matches"
PAGE_ROWS = 25


class InvalidMatchCursor(ValueError):
    """A continuation must describe this selection on this approved genome."""


def _words(value: str) -> str:
    # Decode escaped punctuation inside one concept for search only.
    # The response retains the original condition label and its delimiters.
    if "%" in value or "\\x" in value:
        value = unquote(re.sub(r"\\x([a-fA-F0-9]{2})", r"%\1", value))
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def _identifier(value: str) -> str:
    """Collapse an explicitly repeated namespace such as MONDO:MONDO:123."""
    first, _, rest = value.strip().casefold().partition(":")
    return rest if rest.startswith(first + ":") else value.strip().casefold()


def _phrase(value: str) -> str:
    return " " + _words(value) + " "


_FILTERS = {
    "genes": str.upper,
    "condition_terms": _phrase,
    "condition_ids": _identifier,
    "variation_ids": str,
    "rsids": str.lower,
}


@dataclass(frozen=True)
class Selection:
    """OR within one field, AND across fields on a single ClinVar record."""

    filters: dict[str, list[str]]
    criteria: dict[str, frozenset[str]]
    include_trimmed_sample_alleles: bool = False
    info_fields: tuple[str, ...] = ()

    @classmethod
    def from_params(cls, params: JsonObject) -> Selection:
        filters = {}
        criteria = {}
        for field, normalize in _FILTERS.items():
            if field not in params:
                continue
            values = params[field]
            if not values or any(not v.strip() or not _words(v) for v in values):
                raise ValueError(f"Supply a nonempty list of meaningful {field}.")
            filters[field] = list(dict.fromkeys(v.strip() for v in values))
            criteria[field] = frozenset(normalize(v) for v in filters[field])
        return cls(
            filters,
            criteria,
            include_trimmed_sample_alleles=params.get("include_trimmed_sample_alleles", False),
            info_fields=tuple(params.get("info_fields", ())),
        )

    def accepts(self, record: JsonObject) -> bool:
        f = self.criteria
        if "variation_ids" in f and str(record.get("clinvar_id")) not in f["variation_ids"]:
            return False
        if "genes" in f and f["genes"].isdisjoint(_gene_symbols(record.get("gene_info") or "")):
            return False
        if "rsids" in f:
            ids = _clinvar_rsids((record.get("info") or {}).get("RS"))
            if f["rsids"].isdisjoint(v.lower() for v in ids):
                return False
        if "condition_ids" in f:
            ids = re.split(r"[,|]", record.get("condition_identifiers") or "")
            if f["condition_ids"].isdisjoint(_identifier(x) for x in ids):
                return False
        if "condition_terms" in f:
            labels = [_phrase(s) for s in (record.get("conditions") or "").split("|")]
            if not any(term in label for term in f["condition_terms"] for label in labels):
                return False
        return True


def _row(match: JsonObject, number: int, info_fields: tuple[str, ...]) -> JsonObject:
    """A source record is a VCF aggregate. Never attach its label to an individual submission."""
    record = match["clinvar"]
    sample = match["sample_variant"]
    provenance = match["match_provenance"]
    if type(sample.get("agi_record_offset")) is not int:
        raise ValueError("Invalid ClinVar observation offset")
    return {
        "match_number": number,
        "clinvar": {
            **{
                k: record.get(k)
                for k in (
                    "clinvar_id",
                    "allele_id",
                    "chrom",
                    "pos",
                    "ref",
                    "alt",
                    "hgvs",
                    "conditions",
                    "condition_identifiers",
                    "clinical_significance",
                    "review_status",
                )
            },
            "reported_genes": [g.evidence() for g in reported_genes(record.get("gene_info"))],
            "info": project_info(record["info"], info_fields or COMPACT_INFO_FIELDS),
            **variation_link(record),
        },
        "sample_call": {
            "record_offset": sample["agi_record_offset"],
            **{
                k: sample.get(k)
                for k in ("chrom", "pos", "ref", "alt", "genotype", "depth", "genotype_quality", "filter")
            },
            **{k: sample[k] for k in ("genotype_filter", "observed_alleles", "record_kind") if k in sample},
            **sample_identifiers(sample),
        },
        **{
            k: provenance[k]
            for k in (
                "match_basis",
                "sample_padding",
                "evidence_scope",
                "source_format",
                "liftover",
                "locus_issue",
                "inferred_clinvar_allele",
            )
            if k in provenance
        },
    }


def _cursor(position: int, identity: list[Any]) -> str:
    payload = json.dumps([position, PAGE_ROWS, *identity], sort_keys=True, separators=(",", ":"))
    return f"{position}-{hashlib.sha256(payload.encode()).hexdigest()}"


def incomplete_release(materialized: JsonObject, selection: Selection) -> JsonObject | None:
    """Distinguish an incomplete source before opening any output, even for an empty selection."""
    source = materialized["clinvar_evidence"]
    if not source.get("record_count") or source.get("max_records") is not None:
        reason = "incomplete_clinvar_release"
    elif selection.info_fields and not has_sites_only_source(source):
        reason = "unverified_clinvar_release"
    else:
        return None
    return {
        "status": "source_unavailable",
        "reason": reason,
        "library": library_name_for_clinvar(source["genome_build"]),
        "operation": OPERATION,
    }


def query_matches(
    materialized: JsonObject,
    selection: Selection,
    *,
    cursor: str | None,
    session: JsonObject,
    agi_id: str,
    agi_snapshot_id: str,
    agi_artifact_sha256: str | None,
    evidence_db: Path,
    custom_db: bool,
    export: RowWriter | None = None,
) -> JsonObject:
    """Read a bounded page from the same verified match generation as its coverage."""
    source = materialized["clinvar_evidence"]
    path = Path(materialized["output"])
    stats = materialized["stats"]
    rows = []
    offset = total = count = trimmed = 0
    rules = CLINVAR_TRIMMED_QUERY_VERSION if selection.include_trimmed_sample_alleles else CLINVAR_MATCH_RULE_SET_VERSION
    with output_lock(path):
        manifest = match_manifest(path)
        if (
            manifest.get("sample_input_id") != agi_snapshot_id
            or manifest.get("rule_set_version") != rules
            or manifest.get("clinvar_evidence") != source
            or manifest.get("stats") != stats
            or manifest.get("max_records") is not None
            or manifest.get("max_evidence_per_allele") is not None
            or manifest.get("pass_only") is not True
            or Path(manifest["evidence_db"]).resolve() != evidence_db.resolve()
        ):
            raise ValueError("ClinVar match identity changed")
        release = imported_clinvar_release(evidence_db, matched=source)
        params = {"agi_id": agi_id, "genome_build": manifest["genome_build"], **selection.filters}
        if selection.include_trimmed_sample_alleles:
            params["include_trimmed_sample_alleles"] = True
        if selection.info_fields:
            params["info_fields"] = list(selection.info_fields)
        identity = [
            session,
            params,
            agi_snapshot_id,
            agi_artifact_sha256,
            str(evidence_db.resolve()),
            manifest["output_sha256"],
            source,
            rules,
        ]
        if cursor is not None:
            offset = int(cursor.partition("-")[0])
            if offset <= 0 or cursor != _cursor(offset, identity):
                raise InvalidMatchCursor
        # Filter on the complete source record before projecting visible rows.
        # A request can omit RS from the projection while filtering by rsID.
        for count, match in enumerate(iter_clinvar_matches(path, full_info=True), start=1):
            if match["match_provenance"]["match_basis"] == MATCH_BASIS_TRIMMED_SAMPLE:
                if not selection.include_trimmed_sample_alleles:
                    raise ValueError("Unexpected sample padding comparison")
                trimmed += 1
            if not selection.accepts(match["clinvar"]):
                continue
            visible = offset <= total < offset + PAGE_ROWS
            if visible or export is not None:
                record = _row(match, count, selection.info_fields)
                if visible:
                    rows.append(record)
                if export is not None:
                    export.write(record)
            total += 1
        if count != stats["written_records"] or match_manifest(path) != manifest:
            raise ValueError("Incomplete ClinVar matches")
    if export is not None and export.count != total:
        raise ValueError("Incomplete match export")
    if cursor is not None and not rows:
        raise InvalidMatchCursor
    stop = offset + len(rows)
    actions = []
    if stop < total:
        actions.append(
            {
                "action": "continue_match_query",
                "operation": OPERATION,
                "params": {**params, "cursor": _cursor(stop, identity)},
                **({"required_params": ["db"]} if custom_db else {}),
            }
        )
    info: JsonObject = {
        "operation": OPERATION,
        "personal_context": {"uses_personal_dna": True, "source": "active_genome_index"},
        "query_scope": params,
        "coverage": {
            "source": "clinvar_vcf_aggregate_records",
            "pass_only": manifest["pass_only"],
            "accepted_filters": manifest["accepted_filters"],
            "matched_rows": count,
            **({"trimmed_sample_matches": trimmed} if selection.include_trimmed_sample_alleles else {}),
            **{
                k: stats[k]
                for k in (
                    "scanned_records", "skipped_non_pass_records", "queried_alleles",
                    "matched_alleles", "lift_dropped_alleles",
                )
                if k in stats
            },
        },
        "observations": {"selected_match_rows": total, "emitted_match_rows": len(rows)},
        "next_actions": actions,
        "guidance": ["aggregate_classification:do_not_assign_to_individual_conditions_or_submitters"],
    }
    envelope = (
        evidence_present(**info, answer_readiness=SCOPED_ANSWER_ONLY) if rows else empty_consulted_scope(**info)
    )
    return {
        "status": "completed",
        "coverage_state": "data_returned" if rows else "in_scope_empty",
        "agi_snapshot_id": agi_snapshot_id,
        "clinvar_release": release,
        "match_records": rows,
        **({"match_records_export": export.receipt()} if export is not None else {}),
        "page": {"offset": offset, "emitted": len(rows), "total": total, "remaining": total - stop},
        "evidence_envelope": envelope,
        **(
            {"clinvar_compaction": materialized["clinvar_compaction"]} if "clinvar_compaction" in materialized else {}
        ),
    }
