"""List one genome's rare, potentially functional variants with the evidence for each.

The triage is the deterministic, high-recall first pass before a host agent
reasons over the rows. It reads only what installed libraries can answer
locally, so its candidates are the genome's alleles that have a ClinVar
record; every row keeps its evidence beside it and no row is named the answer.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from ...active_genome_index.reader import ActiveGenomeIndexReader
from ...evidence import envelope as _env
from ...evidence.gnomad_dataset import GNOMAD_API, population_lookup
from ...evidence.store import clinvar_records
from ...runtime.libraries import manager as library_manager
from ...runtime.parameters.observations import DEPTH, GQ
from . import gene_assignment, predicted_effect
from . import observed_variants as observed
from .assessability import matched_genotypes

JsonObject = dict[str, Any]

CAPABILITY_ID = "rare-variants"
TRIAGE_OPERATION = "rare_variants.triage_candidates"
MAX_ALLOWED_POPULATION_FREQUENCY = 0.05

TIER_PATHOGENIC_WITH_CRITERIA = "pathogenic_assertion_with_review_criteria"
TIER_PATHOGENIC_WEAK = "pathogenic_assertion_without_criteria_or_conflicting"
TIER_LOSS_OF_FUNCTION = "loss_of_function_without_pathogenic_assertion"
TIER_PROTEIN_ALTERING = "protein_altering_without_pathogenic_assertion"
REVIEW_TIERS = (TIER_PATHOGENIC_WITH_CRITERIA, TIER_PATHOGENIC_WEAK, TIER_LOSS_OF_FUNCTION, TIER_PROTEIN_ALTERING)
ORDER_WITHIN_TIER = (
    "phenotype_match_count_descending",
    "inheritance_fit",
    "call_confidence",
    "clinvar_review_stars_descending",
    "predicted_effect_class_then_score_descending",
    "reported_allele_frequency_before_unreported_then_ascending",
    "gene_loeuf_ascending",
    "genomic_position",
)

RARE = "rare"
FREQUENCY_NOT_REPORTED = "frequency_not_reported"
FREQUENCY_UNRESOLVED = "frequency_unresolved"
AT_OR_ABOVE_THRESHOLD = "at_or_above_frequency_threshold"

_CALL_CONFIDENCE_ORDER = (
    observed.CONFIDENT_CALL,
    observed.QUALITY_NOT_REPORTED,
    observed.ARRAY_GENOTYPE,
    observed.LOW_QUALITY_CALL,
    observed.UNRESOLVED_CALL,
)
_PREDICTED_CLASS_ORDER = {predicted_effect.DAMAGING: 0, predicted_effect.AMBIGUOUS: 1, predicted_effect.TOLERATED: 2}
_HPO_ID = re.compile(r"HP:\d{7}")


def out_of_scope_hpo_ids(hpo_ids: list[str]) -> JsonObject | None:
    """Refuse phenotype input that is not a list of HPO term identifiers."""

    rejected = [value for value in hpo_ids if not _HPO_ID.fullmatch(value.strip().upper())]
    if not rejected:
        return None
    return {
        "capability": CAPABILITY_ID,
        "status": "out_of_scope_for_input",
        "coverage_state": "out_of_scope_for_input",
        "rejected_hpo_ids": rejected,
        "evidence_envelope": _env.not_assessed(
            operation=TRIAGE_OPERATION,
            reason="hpo_ids must be HPO term identifiers such as HP:0001250",
            query_scope={"hpo_ids": hpo_ids},
            observations={"status": "out_of_scope_for_input"},
            next_actions=[{"action": "normalize_phenotype_terms", "operation": "phenotype.normalize_terms"}],
            guidance=["out_of_scope_for_input:supply_hpo_term_identifiers"],
        ),
    }


def triage_candidates(
    *,
    agi_reader: ActiveGenomeIndexReader,
    agi_id: str,
    custom_db: bool,
    matches_path: Path,
    evidence_db: Path,
    release: JsonObject,
    match_stats: JsonObject,
    genome_build: str,
    hpo_ids: list[str],
    max_population_frequency: float,
    limit: int,
) -> JsonObject:
    """Build the ranked candidate rows from one genome's materialized ClinVar matches."""

    hpo_ids = list(dict.fromkeys(value.strip().upper() for value in hpo_ids))
    agi_callset_scope = agi_reader.callset_scope()
    best, excluded, matched_build = _select_candidates(matches_path)
    matched_allele_count = len(best) + sum(excluded.values())
    clinvar_build = str(matched_build or release["genome_build"] or genome_build)
    reports = clinvar_records.clinvar_info_for_alleles(evidence_db, best, genome_build=clinvar_build)
    stored_frequencies = _stored_frequencies(evidence_db, best, clinvar_build=clinvar_build, genome_build=genome_build)

    candidates: list[JsonObject] = []
    common_pathogenic: list[JsonObject] = []
    allele_by_row_id: dict[str, observed.Allele] = {}
    for allele in sorted(best):
        row = _evidence_row(best[allele], reports[allele], stored_frequencies.get(allele, []), max_population_frequency)
        if row["rarity"]["state"] == AT_OR_ABOVE_THRESHOLD:
            excluded["population_frequency_at_or_above_threshold"] += 1
            if row["clinvar"]["classification"] == observed.PATHOGENIC:
                common_pathogenic.append(row)
                allele_by_row_id[row["row_id"]] = allele
            continue
        allele_by_row_id[row["row_id"]] = allele
        candidates.append(row)

    common_pathogenic.sort(key=lambda row: _position_key(row["variant"]))
    # Resolve all candidates before ranking or pairing them, including
    # partners beyond the display limit and the separate common-allele list.
    reviewed = candidates + common_pathogenic
    selected = {allele_by_row_id[row["row_id"]] for row in reviewed}
    genotypes = matched_genotypes(agi_reader, {allele: best[allele] for allele in sorted(selected)})
    gene_info = {}
    for row in reviewed:
        allele = allele_by_row_id[row["row_id"]]
        row["genotype"] = genotypes[allele]
        gene_info[row["row_id"]] = best[allele]["clinvar"].get("gene_info")

    optional_libraries, repeated_genes = gene_assignment.annotate_genes(candidates, common_pathogenic, gene_info, hpo_ids)
    effects = predicted_effect.predicted_effects_for_alleles(
        sorted(allele_by_row_id[row["row_id"]] for row in candidates), genome_build=clinvar_build
    )

    for row in candidates:
        effect = (effects or {}).get(allele_by_row_id[row["row_id"]])
        if effect:
            row["predicted_effect"] = dict(effect)
        row["review_tier"] = _review_tier(row)

    candidates.sort(key=_ranking_key)
    for rank, row in enumerate(candidates, start=1):
        row["rank"] = rank
    listed = candidates[: max(0, limit)]
    common_listed = common_pathogenic[: max(0, limit)]

    result: JsonObject = {
        "capability": CAPABILITY_ID,
        "status": "completed",
        "coverage_state": "data_returned" if candidates or common_pathogenic else "in_scope_empty",
        "genome_build": genome_build,
        "candidates": listed,
        "pathogenic_assertions_above_frequency_threshold": common_listed,
        "row_order": {"review_tiers": list(REVIEW_TIERS), "order_within_tier": list(ORDER_WITHIN_TIER)},
    }
    coverage = _env._coverage(
        libraries=[observed.clinvar_library(clinvar_build, release)],
        consulted_sources=["active_genome_index", "clinvar"],
    )
    coverage.update(_match_coverage(agi_callset_scope, match_stats, matched_allele_count))
    coverage.update(
        {
            "excluded_allele_counts": dict(excluded),
            "max_population_frequency": max_population_frequency,
            "frequency_sources": ["clinvar_reported_exac_go_esp_1000_genomes", "stored_gnomad_lookups"],
            "consequence_source": observed.CONSEQUENCE_SOURCE,
            "predicted_effect": (
                "predictor_not_connected"
                if effects is None
                else {"alleles_with_prediction": sum(1 for row in candidates if "predicted_effect" in row)}
            ),
            "phase": "not_determined",
        }
    )
    tier_counts = Counter(row["review_tier"] for row in candidates)
    criteria = {
        "min_depth": DEPTH.value(),
        "min_genotype_quality": GQ.value(),
        "max_population_frequency": max_population_frequency,
        "hpo_ids": hpo_ids,
    }
    unresolved = Counter(row["genotype"]["issue"] for row in candidates if "issue" in row["genotype"])
    envelope_fields: JsonObject = {
        "operation": TRIAGE_OPERATION,
        "query_scope": {
            "genome_build": genome_build,
            **criteria,
            "limit": limit,
        },
        "personal_context": _env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        "coverage": coverage,
        "observations": {
            "candidate_count": len(candidates),
            "listed_candidate_count": len(listed),
            "candidates_beyond_limit": len(candidates) - len(listed),
            "review_tier_counts": {tier: tier_counts[tier] for tier in REVIEW_TIERS if tier_counts[tier]},
            "genes_with_more_than_one_candidate": repeated_genes,
            "unresolved_candidate_genotypes": dict(unresolved),
            "pathogenic_assertions_above_frequency_threshold_count": len(common_pathogenic),
            "listed_pathogenic_assertions_above_frequency_threshold_count": len(common_listed),
            "pathogenic_assertions_above_frequency_threshold_beyond_limit": len(common_pathogenic) - len(common_listed),
        },
    }
    scope_code = "candidates_restricted_to_alleles_with_clinvar_record:state_that_other_variants_were_not_assessed"
    next_actions: list[JsonObject] = []
    if not candidates and not common_pathogenic:
        envelope = _env.empty_consulted_scope(
            guidance=["not_observed_in_consulted_scope:do_not_imply_clinical_negative", scope_code],
            **envelope_fields,
        )
    else:
        guidance = ["ranked_evidence_rows:weigh_each_row_evidence_before_naming_a_variant", scope_code]
        pathogenic_observed = bool(tier_counts[TIER_PATHOGENIC_WITH_CRITERIA] or common_pathogenic)
        if pathogenic_observed:
            guidance.append("pathogenic_assertion_observed:recommend_clinical_confirmation_before_acting")
        else:
            guidance.append("no_reviewed_pathogenic_assertion_among_candidates:present_rows_as_leads_not_findings")
        if any("overlapping_genes" in row for row in listed + common_listed):
            guidance.append("multiple_overlapping_genes:do_not_assign_the_consequence_to_a_specific_gene")
        if any(row["inheritance_fit"]["state"] == gene_assignment.POSSIBLE_COMPOUND_HETEROZYGOTE for row in listed):
            guidance.append("two_variants_in_one_gene_phase_unknown:do_not_state_both_gene_copies_affected")
        if any(row["rarity"]["state"] == FREQUENCY_UNRESOLVED for row in listed):
            guidance.append("population_counts_incomplete:check_counts_before_calling_row_rare")
        if any(row["rarity"]["state"] == FREQUENCY_NOT_REPORTED for row in listed):
            guidance.append("population_frequency_not_reported:fetch_population_frequency_before_calling_row_rare")
            for row in listed:
                if row["rarity"]["state"] == FREQUENCY_NOT_REPORTED and (lookup := population_lookup(row["variant"])):
                    row["population_lookup"] = lookup
            if any("population_lookup" in row for row in listed):
                next_actions.append(
                    {
                        "action": "fetch_population_frequency_for_row",
                        "operation": "gnomad.fetch_population_frequency",
                        "params_from": "candidates[].population_lookup",
                        **({"required_params": ["db"]} if custom_db else {}),
                    }
                )
        if any(row["genotype"]["call_confidence"] != observed.CONFIDENT_CALL for row in listed + common_listed):
            guidance.append("unconfirmed_genotype:recommend_clinical_test_before_acting")
        if any((row.get("predicted_effect") or {}).get("composite_model") for row in listed):
            guidance.append("composite_prediction_model:do_not_double_count_dependent_sources")
        if unresolved or any("issue" in row["genotype"] for row in common_listed):
            guidance.append("unresolved_genotype:do_not_infer_inheritance_or_carrier_status")
        for name, rows in (
            ("candidates", candidates),
            ("pathogenic_assertions_above_frequency_threshold", common_pathogenic),
        ):
            if len(rows) > limit:
                next_actions.append(
                    {
                        "action": f"list_remaining_{name}", "operation": TRIAGE_OPERATION,
                        "params": {"agi_id": agi_id, **criteria, "limit": len(rows)},
                        **({"required_params": ["db"]} if custom_db else {}),
                    }
                )
        envelope = _env.evidence_present(
            answer_readiness=_env.NEEDS_CLINICAL_CONFIRMATION if pathogenic_observed else _env.SCOPED_ANSWER_ONLY,
            guidance=guidance,
            next_actions=next_actions,
            **envelope_fields,
        )
    for library, source, available in optional_libraries:
        if not available:
            _env.note_missing_library(envelope, library_manager.status(library))
        else:
            envelope["coverage"]["libraries"].append({"library": library, "state": "installed"})
            envelope["coverage"]["consulted_sources"].append(source)
    if effects is not None and any(
        (effect or {}).get("predictor") == "alphagenome_avi" for effect in effects.values()
    ):
        envelope["coverage"]["libraries"].append({"library": "alphagenome-avi-grch38", "state": "installed"})
        envelope["coverage"]["consulted_sources"].append("alphagenome_avi")
    result["evidence_envelope"] = envelope
    return result


def _match_coverage(agi_scope: str, stats: JsonObject, distinct_matches: int) -> JsonObject:
    """Compare like units. Multiple observations can match one ClinVar allele."""
    unmapped = stats["lift_dropped_alleles"]
    compared = stats["queried_alleles"] - unmapped
    matched = stats["matched_alleles"]
    coverage: JsonObject = {"genome_source_scope": agi_scope}
    if unmapped:
        coverage["alleles_not_mapped_to_clinvar_build"] = unmapped
    if distinct_matches != matched:
        coverage["distinct_alleles_with_a_clinvar_record"] = distinct_matches
    if agi_scope == "array_positions":
        coverage.update(
            candidate_restriction="array_genotypes_carrying_an_allele_with_a_clinvar_record",
            array_genotypes_read=stats["scanned_records"],
            array_alleles_compared=compared,
            alleles_with_a_clinvar_record=matched,
        )
    else:
        coverage.update(
            candidate_restriction="variant_alleles_with_a_clinvar_record",
            variant_alleles_compared=compared,
            variant_alleles_with_a_clinvar_record=matched,
            variant_alleles_without_a_clinvar_record_not_assessed=compared - matched,
            variant_records_not_passing_filter_not_compared=stats["skipped_non_pass_records"],
        )
    return coverage


def _select_candidates(
    matches_path: Path,
) -> tuple[dict[observed.Allele, JsonObject], Counter[str], str | None]:
    """Qualify each record before ranking. Count each excluded allele exactly once."""
    best: dict[observed.Allele, JsonObject] = {}
    rejected: dict[observed.Allele, str] = {}
    build = None
    for match in clinvar_records.iter_clinvar_matches(matches_path):
        record = match["clinvar"]
        build = build or record["genome_build"]
        allele = observed.clinvar_allele(record)
        label = observed.classification(record)
        if label == observed.BENIGN:
            rejected.setdefault(allele, "benign_or_likely_benign_classification")
            continue
        if label not in observed.PATHOGENIC_SIGNALS:
            consequence = observed.consequence(record) or {}
            if consequence.get("class") not in {observed.LOSS_OF_FUNCTION, observed.PROTEIN_ALTERING}:
                rejected[allele] = "no_protein_altering_consequence_and_no_pathogenic_assertion"
                continue
        # The last tie-break compares the entire match, including GENEINFO.
        # Permuting its tokens must not select a different record for this allele.
        gene_info = record.get("gene_info") or ""
        if "|" in gene_info:
            ordered = "|".join(sorted(gene_info.split("|")))
            match = {**match, "clinvar": {**record, "gene_info": ordered}}
        best[allele] = observed.preferred_match(best.get(allele), match)
    excluded = Counter(reason for allele, reason in rejected.items() if allele not in best)
    return best, excluded, build


def _stored_frequencies(
    evidence_db: Path,
    matches: dict[observed.Allele, JsonObject],
    *,
    clinvar_build: str,
    genome_build: str,
) -> dict[observed.Allele, list[JsonObject]]:
    """Keep each measured frequency on its own assembly. Never pool denominators."""
    stored = clinvar_records.stored_global_population_frequencies(evidence_db, matches, genome_build=clinvar_build)
    if genome_build == clinvar_build:
        return stored
    # The matcher has already linked each ClinVar record to an observed allele.
    # A lookup requested from the candidate uses the sample's native coordinates.
    native = {key: observed.clinvar_allele(observed.variant_identity(match)) for key, match in matches.items()}
    sample_rows = clinvar_records.stored_global_population_frequencies(evidence_db, native.values(), genome_build=genome_build)
    return {
        key: [
            *({**r, "genome_build": genome_build} for r in sample_rows.get(allele, [])),
            *({**r, "genome_build": clinvar_build} for r in stored.get(key, [])),
        ]
        for key, allele in native.items()
    }


def _evidence_row(
    match: JsonObject, reports: list[JsonObject], stored_frequencies: list[JsonObject], max_population_frequency: float
) -> JsonObject:
    identity = observed.variant_identity(match)
    row: JsonObject = {"row_id": observed.row_id(identity), "variant": identity}
    row["rarity"] = _rarity(
        [
            *observed.clinvar_reported_frequencies(reports),
            *(
                {key: value for key, value in frequency.items() if value is not None}
                for frequency in stored_frequencies
                if frequency.get("allele_frequency") is not None
            ),
        ],
        max_population_frequency,
    )
    consequence = observed.consequence(match["clinvar"])
    if consequence:
        row["consequence"] = consequence
    row["clinvar"] = observed.clinvar_evidence(match["clinvar"])
    return row


def _rarity(frequencies: list[JsonObject], max_population_frequency: float) -> JsonObject:
    if not frequencies:
        return {"state": FREQUENCY_NOT_REPORTED}
    estimates = []
    for record in frequencies:
        if record.get("reported_by") != GNOMAD_API:
            # File annotations can be independent estimates without allele counts.
            estimates.append(float(record["allele_frequency"]))
        elif record.get("allele_number") and record.get("allele_count") is not None:
            # The caller validated the API count pair. Preserve the supplied
            # precision in the evidence, but compare the same ratio even if
            # the service omitted AF or rounded it across the cutoff.
            estimates.append(record["allele_count"] / record["allele_number"])
    highest = max(estimates, default=None)
    if highest is not None and highest >= max_population_frequency:
        state = AT_OR_ABOVE_THRESHOLD
    elif len(estimates) < len(frequencies):
        return {"state": FREQUENCY_UNRESOLVED, "frequencies": frequencies}
    else:
        state = RARE
    return {"state": state, "max_allele_frequency": highest, "frequencies": frequencies}


def _review_tier(row: JsonObject) -> str:
    clinvar = row["clinvar"]
    if clinvar["classification"] == observed.PATHOGENIC and clinvar["review_stars"] >= 1:
        return TIER_PATHOGENIC_WITH_CRITERIA
    if clinvar["classification"] in observed.PATHOGENIC_SIGNALS:
        return TIER_PATHOGENIC_WEAK
    if row.get("consequence", {}).get("class") == observed.LOSS_OF_FUNCTION:
        return TIER_LOSS_OF_FUNCTION
    return TIER_PROTEIN_ALTERING


def _ranking_key(row: JsonObject) -> tuple[Any, ...]:
    fit_state = row["inheritance_fit"]["state"]
    effect = row.get("predicted_effect")
    return (
        REVIEW_TIERS.index(row["review_tier"]),
        -row.get("phenotype_match", {}).get("matched_count", 0),
        next(index for index, states in enumerate(gene_assignment.INHERITANCE_FIT_ORDER) if fit_state in states),
        _CALL_CONFIDENCE_ORDER.index(row["genotype"]["call_confidence"]),
        -row["clinvar"]["review_stars"],
        _PREDICTED_CLASS_ORDER.get(effect["predicted_class"], 1) if effect else 1,
        -float(effect["score"]) if effect else 0.0,
        "max_allele_frequency" not in row["rarity"],
        row["rarity"].get("max_allele_frequency", 0.0),
        row.get("gene_constraint", {}).get("loeuf", float("inf")),
        _position_key(row["variant"]),
    )


def _position_key(variant: JsonObject) -> tuple[int, str, int, str, str]:
    chrom = str(variant["chrom"]).removeprefix("chr")
    order = int(chrom) if chrom.isdigit() else {"X": 23, "Y": 24, "M": 25, "MT": 25}.get(chrom, 99)
    return (order, chrom, int(variant["pos"]), str(variant["ref"]), str(variant["alt"]))
