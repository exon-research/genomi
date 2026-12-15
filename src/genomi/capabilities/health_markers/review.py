"""Compose independent marker and ClinVar evidence for one approved index."""

from __future__ import annotations

from typing import Any

from ...evidence import envelope as env
from ..clinvar.inventory import inventory_table
from . import genotyping

JsonObject = dict[str, Any]
OPERATION = "health_markers.review_genome"


def genome_review(
    markers: JsonObject,
    scan: JsonObject | None,
    *,
    agi_snapshot_id: str | None,
    agi_callset_scope: str,
) -> JsonObject:
    marker_envelope = markers["evidence_envelope"]
    observations = dict(marker_envelope["observations"])
    guidance = list(marker_envelope["guidance"])
    actions = list(marker_envelope["next_actions"])
    consulted = list(marker_envelope["coverage"]["consulted_sources"])
    conflicts = {
        row["position"]: row["conflicting_genotypes"]
        for row in markers["marker_calls"]
        if row.get("conflicting_genotypes")
    }
    if conflicts:
        guidance.append("discordant_genotypes:resolve_conflict_before_personal_interpretation")
    if scan is None:
        clinvar = {"status": "not_assessed", "reason": "genome_build_mismatch_suspected"}
    elif scan["status"] == "requires_library_install":
        clinvar = {"status": scan["status"], "ask_user": scan["ask_user"]}
    elif scan["status"] == "source_unavailable":
        clinvar = {key: scan[key] for key in ("status", "reason", "library") if key in scan}
        guidance.append("clinvar_source_unavailable:limit_interpretation_to_consulted_markers")
    else:
        consulted.append("clinvar")
        clinvar = inventory_table(scan, row_budget=18)
        if conflicts:
            for group in clinvar["candidates_by_evidence_group"]:
                group["candidates"] = [_reconcile_call(row, conflicts) for row in group["candidates"]]
        observations["clinvar_candidate_count"] = clinvar["summary"]["selected_candidate_variants"]
        if any(group["emitted"] < group["selected"] for group in clinvar["candidates_by_evidence_group"]):
            guidance.append("candidate_table_truncated:report_displayed_and_total_counts")
            actions.append({"action": "inspect_candidate_groups", "operation": "clinvar.scan_candidates"})
        if observations["clinvar_candidate_count"]:
            guidance.append("clinvar_matches:verify_genotype_support_and_inheritance_before_interpretation")
    fields = {
        "operation": OPERATION,
        "query_scope": {
            **marker_envelope["query_scope"],
            "agi_snapshot_id": agi_snapshot_id,
            "agi_callset_scope": agi_callset_scope,
        },
        "personal_context": marker_envelope["personal_context"],
        "coverage": env._coverage(consulted_sources=consulted),
        "observations": observations,
        "guidance": [*guidance, "independent_evidence_sources:report_marker_and_clinvar_findings_separately"],
        "next_actions": actions,
    }
    if scan is None:
        envelope = env.not_assessed(reason="genome_build_mismatch_suspected", **fields)
    elif observations["effect_allele_observed_marker_count"] or observations.get("clinvar_candidate_count"):
        envelope = env.evidence_present(answer_readiness=env.SCOPED_ANSWER_ONLY, **fields)
    elif observations["call_state_counts"][genotyping.GENOTYPE_OBSERVED] or "clinvar" in consulted:
        envelope = env.empty_consulted_scope(**fields)
    else:
        envelope = env.not_assessed(reason="no_confident_marker_genotypes", **fields)
    if scan is not None and scan["status"] == "requires_library_install":
        env.note_missing_library(envelope, scan["missing_library"])

    # Independent of the candidate table's sort order, classification and cap.
    calls = sorted(markers["marker_calls"], key=lambda row: not genotyping.confident_copies(row))
    return {
        "evidence_envelope": envelope,
        "status": "completed" if "clinvar" in consulted else "partial",
        "coverage_state": "data_returned" if observations.get("clinvar_candidate_count") else markers["coverage_state"],
        "genome_build": markers["genome_build"],
        "haplotype_calls": markers["haplotype_calls"],
        "marker_calls": calls,
        "marker_evidence": markers["marker_evidence"],
        "clinical_measurements": markers["clinical_measurements"],
        "clinvar": clinvar,
        "not_screened": [
            item
            for item in markers["not_covered_by_marker_screen"]
            if "clinvar" not in consulted or item.get("operation") != "clinvar.scan_candidates"
        ],
    }


def _reconcile_call(row: JsonObject, conflicts: JsonObject) -> JsonObject:
    """A single matched record cannot settle a discordant site."""
    chrom, pos, _ = row["variant"].split("-", 2)
    calls = conflicts.get(f"{chrom.removeprefix('chr')}:{pos}")
    if not calls:
        return row
    call_fields = {"genotype", "observed_alleles", "homozygous_alternate", "filter", "depth", "genotype_quality"}
    return {
        **{key: value for key, value in row.items() if key not in call_fields},
        "genotype_support": "unknown",
        "conflicting_genotypes": calls,
    }
