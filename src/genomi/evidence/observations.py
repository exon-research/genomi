"""Map measurement results to the evidence actually available for interpretation."""

from collections import Counter
from typing import Any

from . import envelope as env

_INDEX_FIELDS = {
    "active_genome_index.join_sites": ("site_count", "unplaced_sites", "overlapping_sites", "record_overlaps"),
    "active_genome_index.query_records": ("region_count", "record_overlaps"),
    "active_genome_index.classify_callset_qc": (
        "input_type",
        "has_depth",
        "has_reference_blocks",
    ),
    "active_genome_index.classify_genotype_support": (
        "support_status",
        "evidence_class",
    ),
    "active_genome_index.classify_region_callability": (
        "callability_status",
        "covered_bases",
        "requested_bases",
    ),
}


def measured_envelope(operation: str, result: dict[str, Any]) -> dict[str, Any] | None:
    status = result.get("status")
    if status not in {"completed", "matched", "no_match", "not_matched"} and not (
        operation == "clinvar.match_variants" and status == "cached"
    ):
        return None
    if operation in _INDEX_FIELDS:
        facts = {key: result[key] for key in _INDEX_FIELDS[operation] if key in result}
        scope = {
            k: result[k] for k in ("genome_build", "variant", "region") if k in result
        }
        sources = ["active_genome_index"]
        if operation == "active_genome_index.classify_genotype_support" and result.get("results"):
            rows = result["results"]
            facts["support_counts"] = dict(Counter(row["support_status"] for row in rows))
            scope["requested_alleles"] = len(rows)
            if any(row.get("read_panels") for row in rows):
                sources.append("agi_read_panels")
            if any(row.get("genome_tracks") for row in rows):
                sources.append("agi_genome_tracks")
        if not facts:
            return None
        if operation == "active_genome_index.join_sites":
            sources.append("supplied_site_table")
            scope["overlaps_only"] = result["overlaps_only"]
        if result.get("mask") and "record_overlaps" in facts:
            sources.append("supplied_bed_mask")
        if assessment := result.get("retained_assessment"):
            facts["retained_assessment_state"] = assessment["state"]
            if "panel_member" in assessment:
                sources.append("agi_read_panels")
            if "track_member" in assessment:
                sources.append("agi_genome_tracks")
        context = dict(
            operation=operation,
            observations=facts,
            query_scope=scope,
            personal_context=env._personal_context(uses_personal_dna=True),
            coverage=env._coverage(consulted_sources=sources),
        )
        if result.get("reference_pending"):
            return env.not_assessed(
                **context,
                reason="reference_pending",
                guidance=[
                    "reference_pending:wait_for_reference_pass_before_absence_claims"
                ],
            )
        if "record_overlaps" in facts:
            context["guidance"] = ["unfiltered_observations:verify_genotype_support_and_callability_before_personal_claims"]
            if not facts["record_overlaps"]:
                return env.empty_consulted_scope(**context)
        if ("support_status" in facts and facts["support_status"] != "supported") or (
            "support_counts" in facts and not facts["support_counts"].get("supported")
        ):
            return env.not_assessed(
                **context,
                reason="genotype_support_insufficient",
                guidance=[
                    "genotype_support_insufficient:withhold_personal_allele_claim"
                ],
            )
        return env.evidence_present(**context, answer_readiness=env.SCOPED_ANSWER_ONLY)
    if operation == "clinvar.match_variants":
        from .store.clinvar_match import match_filter_coverage

        stats = result.get("stats") or {}
        if "matched_alleles" in stats:
            count = stats["matched_alleles"]
            context = dict(
                operation=operation,
                observations={"matched_alleles": count},
                personal_context=env._personal_context(uses_personal_dna=True),
                coverage={
                    **env._coverage(consulted_sources=["active_genome_index", "clinvar"]),
                    **match_filter_coverage(pass_only=True),
                },
            )
            if not count:
                return env.empty_consulted_scope(**context)
            return env.evidence_present(
                **context, answer_readiness=env.SCOPED_ANSWER_ONLY
            )
    if operation == "phenotype.normalize_terms" and "normalized_phenotypes" in result:
        return env.not_assessed(
            operation=operation,
            reason="normalized_terms_only",
            observations={
                "normalized_count": len(result.get("normalized_phenotypes") or [])
            },
            guidance=["normalized_terms_only:retrieve_evidence_before_interpretation"],
        )
    if operation == "prs.fetch_score_metadata" and result.get("metadata"):
        return env.not_assessed(
            operation=operation,
            reason="metadata_only",
            guidance=[env.SOURCE_METADATA_ONLY_GUIDANCE],
        )
    if operation.startswith("sequence."):
        # Report the computational scope without copying the sequence into the envelope.
        if (
            operation == "sequence.match_reference"
            and result.get("reference_matches") == []
        ):
            return env.empty_consulted_scope(
                operation=operation, observations={"reference_match_count": 0}
            )
        if status in {"completed", "matched"} and (
            "query" in result or "summary" in result
        ):
            return env.evidence_present(
                operation=operation,
                answer_readiness=env.SCOPED_ANSWER_ONLY,
                observations={"status": status},
            )
    return None
