"""Operation entry points for the health-markers capability."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...evidence import envelope as _env
from . import catalog, genotyping, measurement_catalog
from .actions import LIST_DOMAINS_OPERATION, SCAN_MARKERS_OPERATION, marker_effect_action, measurement_action

JsonObject = dict[str, Any]


def list_domains(domain_ids: list[str] | None = None) -> JsonObject:
    """List the catalog, or give the cited effects for selected public domains."""

    selected = list(dict.fromkeys(domain_ids)) if domain_ids else None
    result: JsonObject = {
        "capability": catalog.CAPABILITY_ID,
        "domains": catalog.domain_summary(selected),
        "supported_genome_builds": list(catalog.SUPPORTED_GENOME_BUILDS),
        "not_covered_by_marker_screen": list(catalog.NOT_COVERED_BY_MARKER_SCREEN),
        "coverage_state": "data_returned",
    }
    if selected is None:
        result["measurement_analytes"] = measurement_catalog.analyte_summary()
        result["measurement_sources"] = measurement_catalog.cited_sources(list(measurement_catalog.SOURCES))
        return result

    query_scope = {"domain_ids": selected}
    if refusal := _domain_refusal(LIST_DOMAINS_OPERATION, query_scope):
        return refusal
    result["marker_evidence"] = [
        {
            **_evidence_row(record),
            "effect_allele": record["effect_allele"],
            "other_allele": record["other_allele"],
            "locus": record["locus"],
        }
        for record in catalog.marker_records(selected)
    ]
    result["evidence_envelope"] = _env.evidence_present(
        operation=LIST_DOMAINS_OPERATION,
        query_scope=query_scope,
        coverage=_env._coverage(consulted_sources=["genomi_health_marker_catalog"]),
        observations={"marker_count": len(result["marker_evidence"])},
        answer_readiness=_env.SCOPED_ANSWER_ONLY,
        guidance=["public_marker_evidence:do_not_infer_a_personal_genotype"],
    )
    return result


def _domain_refusal(operation: str, query_scope: JsonObject) -> JsonObject | None:
    unknown = [domain for domain in query_scope["domain_ids"] if domain not in catalog.DOMAIN_DEFINITIONS]
    if not unknown:
        return None
    return {
        "capability": catalog.CAPABILITY_ID,
        "status": "out_of_scope_for_input",
        "coverage_state": "out_of_scope_for_input",
        "unknown_domain_ids": unknown,
        "declared_domain_ids": list(catalog.DOMAIN_DEFINITIONS),
        "evidence_envelope": _env.not_assessed(
            operation=operation,
            reason="domain_ids names a domain outside the declared marker domains",
            query_scope=query_scope,
            personal_context=_env._personal_context(uses_personal_dna=operation == SCAN_MARKERS_OPERATION),
            observations={"status": "out_of_scope_for_input"},
            guidance=["out_of_scope_for_input:use_declared_domain_ids"],
        ),
    }


def scan_markers(
    reader: ActiveGenomeIndexReader,
    *,
    genome_build: str,
    agi_id: str | None = None,
    domain_ids: list[str] | None = None,
    reference_fasta: Path | None = None,
) -> JsonObject:
    """Genotype every curated marker (or the selected domains) in one genome.

    ``marker_calls`` is what this genome shows at every marker;
    ``marker_evidence`` is the cited record for each marker a genotype was
    read at, joined by ``rsid``.
    """

    selected_domains = list(dict.fromkeys(domain_ids or catalog.DOMAIN_DEFINITIONS))
    query_scope: JsonObject = {"genome_build": genome_build, "domain_ids": selected_domains}
    if agi_id:
        query_scope["agi_id"] = agi_id
    if refusal := _domain_refusal(SCAN_MARKERS_OPERATION, query_scope):
        return refusal
    personal_context = _env._personal_context(uses_personal_dna=True, source="active_genome_index")

    marker_calls: list[JsonObject] = []
    marker_evidence: list[JsonObject] = []
    haplotype_calls: list[JsonObject] = []
    clinical_measurements: list[JsonObject] = []
    genotyped_domains: list[str] = []
    call_state_counts = dict.fromkeys(genotyping.CALL_STATES, 0)
    effect_allele_markers = 0
    with reader.locus_genotypes() as resolver:
        for domain_id in selected_domains:
            definition = catalog.DOMAIN_DEFINITIONS[domain_id]
            observations_by_rsid: dict[str, JsonObject] = {}
            for record in catalog.marker_records([domain_id]):
                observation = genotyping.observe_marker(
                    resolver, record, genome_build=genome_build, reference_fasta=reference_fasta
                )
                observations_by_rsid[record["rsid"]] = observation
                call_state_counts[observation["call_state"]] += 1
                if observation["call_state"] == genotyping.GENOTYPE_OBSERVED and observation["effect_allele_copies"]:
                    effect_allele_markers += 1
                locus = record["locus"][genome_build]
                marker_calls.append(
                    {
                        "rsid": record["rsid"],
                        "gene": record["gene"],
                        "allele_name": record["allele_name"],
                        "condition": definition["label"],
                        "domain_id": domain_id,
                        "position": f"{locus['chrom']}:{locus['pos']}",
                        "effect_allele": record["effect_allele"],
                        **{key: value for key, value in observation.items() if key != "effect_first_phases"},
                    }
                )
                if "observed_genotype" in observation:
                    marker_evidence.append(_evidence_row(record))
            if any(
                observation["call_state"] == genotyping.GENOTYPE_OBSERVED for observation in observations_by_rsid.values()
            ):
                genotyped_domains.append(domain_id)
                clinical_measurements.extend(
                    {"domain_id": domain_id, **measurement}
                    for measurement in measurement_catalog.clinical_measurements(domain_id)
                )
            if definition.get("haplotype_system") == "apoe_epsilon":
                haplotype_calls.append({"domain_id": domain_id, **genotyping.apoe_epsilon_call(observations_by_rsid)})

    genotyped = call_state_counts[genotyping.GENOTYPE_OBSERVED]
    marker_count = len(marker_calls)
    result = {
        "capability": catalog.CAPABILITY_ID,
        "status": "completed",
        "coverage_state": "data_returned" if marker_evidence else "in_scope_empty",
        "genome_build": genome_build,
        "marker_calls": marker_calls,
        "haplotype_calls": haplotype_calls,
        "marker_evidence": marker_evidence,
        "clinical_measurements": clinical_measurements,
        "not_covered_by_marker_screen": list(catalog.NOT_COVERED_BY_MARKER_SCREEN),
    }
    envelope_fields: JsonObject = {
        "operation": SCAN_MARKERS_OPERATION,
        "query_scope": query_scope,
        "personal_context": personal_context,
        "coverage": _env._coverage(consulted_sources=["genomi_health_marker_catalog", "active_genome_index"]),
        "observations": {
            "marker_count": marker_count,
            "effect_allele_observed_marker_count": effect_allele_markers,
            "call_state_counts": call_state_counts,
        },
    }
    scan_guidance = []
    if call_state_counts[genotyping.LOW_QUALITY_GENOTYPE]:
        scan_guidance.append("low_quality_genotype:report_as_unconfirmed_and_recommend_clinical_test")
    if genotyped + call_state_counts[genotyping.LOW_QUALITY_GENOTYPE] < marker_count:
        scan_guidance.append("marker_not_genotyped:do_not_report_as_effect_allele_absent")
    if clinical_measurements:
        # A routine lab value shows whether a marker's effect is being
        # expressed; the genotype alone does not.
        scan_guidance.append("clinical_measurements_listed:relate_genotype_to_user_supplied_measurements")
    relatable_analytes = [
        pair["analyte"] for pair in measurement_catalog.MEASUREMENT_PAIRS if pair["domain"] in genotyped_domains
    ]
    next_actions = [measurement_action(relatable_analytes, agi_id=agi_id)] if relatable_analytes and agi_id else []
    if not marker_evidence and domain_ids:
        next_actions.append(marker_effect_action(selected_domains, agi_id=None))
    other_build = _other_build_with_marker_reads(reader, selected_domains, genome_build) if not marker_evidence else None
    if other_build:
        # Nothing was read on the index's build, yet called records carry marker
        # alleles at the other build's coordinates: the index build is suspect.
        envelope_fields["observations"]["markers_read_at_other_build_coordinates"] = other_build
        result["evidence_envelope"] = _env.not_assessed(
            reason="marker alleles were found at another genome build's coordinates and none at this build's",
            guidance=["genome_build_mismatch_suspected:reparse_source_with_other_genome_build"],
            next_actions=[
                {
                    "action": "reparse_source_with_genome_build",
                    "operation": "genomi.parse_source",
                    "params": {"genome_build": other_build["genome_build"], "force": True},
                }
            ],
            **envelope_fields,
        )
    elif not genotyped:
        result["evidence_envelope"] = _env.not_assessed(
            reason="no curated marker has a confident genotype in this Active Genome Index",
            guidance=scan_guidance,
            next_actions=next_actions,
            **envelope_fields,
        )
    elif not effect_allele_markers:
        result["evidence_envelope"] = _env.empty_consulted_scope(
            guidance=[
                "effect_allele_not_observed:state_per_marker_without_ruling_out_condition",
                "marker_screen_scope:report_what_was_not_screened",
                *scan_guidance,
            ],
            next_actions=next_actions,
            **envelope_fields,
        )
    else:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.SCOPED_ANSWER_ONLY,
            guidance=[
                "single_marker_evidence:do_not_present_as_diagnosis_or_overall_risk",
                "marker_screen_scope:report_what_was_not_screened",
                *scan_guidance,
            ],
            next_actions=next_actions,
            **envelope_fields,
        )
    return result


def _other_build_with_marker_reads(
    reader: ActiveGenomeIndexReader, domain_ids: list[str], genome_build: str
) -> JsonObject | None:
    records = catalog.marker_records(domain_ids)
    for other_build in catalog.SUPPORTED_GENOME_BUILDS:
        if other_build == genome_build:
            continue
        marker_count = genotyping.markers_read_from_source_records(reader, records, genome_build=other_build)
        if marker_count:
            return {"genome_build": other_build, "marker_count": marker_count}
    return None


def _evidence_row(record: JsonObject) -> JsonObject:
    return {
        key: record[key]
        for key in (
            "rsid",
            "marker_class",
            "evidence_tier",
            "established_effect",
            "established_caveats",
            "out_of_scope_claims",
            "sources",
        )
    }
