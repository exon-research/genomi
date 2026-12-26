"""Set each accepted lab measurement beside the marker genotype that bears on it.

Each pairing states the measurement as supplied, where it sits against the
cited thresholds, the genotype class read from the Active Genome Index, and a
comparison only where a cited threshold or interval supports one. A genotype
that was not read and a measurement that was not supplied are reported as
not assessed.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...evidence import envelope as _env
from . import catalog, genotyping, measurement_catalog
from .actions import RELATE_MEASUREMENTS_OPERATION

JsonObject = dict[str, Any]

GENOTYPE_CLASS_OBSERVED = "genotype_class_observed"
GENOTYPE_NOT_ASSESSED = "not_assessed"
LEVEL_DIFFERS_BY_GROUP = "differs_by_threshold_group"
NOT_COMPARED = "not_compared"

# The comparison a cited raised threshold supports, by genotype predisposition and measurement level.
_THRESHOLD_COMPARISONS = {
    (measurement_catalog.PREDISPOSITION_PRESENT, measurement_catalog.RAISED): (
        "predisposition_present_and_raised_threshold_met"
    ),
    (measurement_catalog.PREDISPOSITION_PRESENT, measurement_catalog.NO_THRESHOLD_MET): (
        "predisposition_present_and_no_cited_threshold_met"
    ),
    (measurement_catalog.PREDISPOSITION_NOT_OBSERVED, measurement_catalog.RAISED): (
        "raised_threshold_met_and_predisposition_not_observed_at_screened_markers"
    ),
    (measurement_catalog.PREDISPOSITION_NOT_OBSERVED, measurement_catalog.NO_THRESHOLD_MET): (
        "no_cited_threshold_met_and_predisposition_not_observed_at_screened_markers"
    ),
}
_COMPARATORS = {
    ">": lambda value, threshold: value > threshold,
    ">=": lambda value, threshold: value >= threshold,
}
_MEASUREMENT_GUIDANCE = "user_supplied_dated_measurement:state_its_date_with_each_comparison"


def refuse_measurements(refused: list[JsonObject]) -> JsonObject:
    """The result when no supplied measurement is inside the declared scope."""

    result: JsonObject = {
        "capability": catalog.CAPABILITY_ID,
        "status": "out_of_scope_for_input",
        "coverage_state": "out_of_scope_for_input",
        "refused_measurements": refused,
        "declared_analytes": measurement_catalog.analyte_scope(),
    }
    result["evidence_envelope"] = _env.not_assessed(
        operation=RELATE_MEASUREMENTS_OPERATION,
        reason="no supplied measurement names a declared analyte with a declared unit, an accepted value, and a past date",
        observations={"status": "out_of_scope_for_input", "refused_measurement_count": len(refused)},
        guidance=["out_of_scope_for_input:resupply_with_declared_analytes_units_and_value_ranges"],
    )
    return result


def relate_measurements(
    reader: ActiveGenomeIndexReader,
    *,
    agi_id: str,
    genome_build: str,
    accepted: list[JsonObject],
    refused: list[JsonObject],
    reference_fasta: Path | None = None,
) -> JsonObject:
    """Pair accepted measurements with the genotype of their marker domain in one genome."""

    pairs = [
        (measurement, pair)
        for pair in measurement_catalog.MEASUREMENT_PAIRS
        for measurement in sorted(accepted, key=lambda row: row["date"])
        if measurement["analyte"] == pair["analyte"]
    ]
    with reader.locus_genotypes() as resolver:
        genotypes = {
            domain_id: domain_genotype(
                domain_id,
                {
                    record["rsid"]: genotyping.observe_marker(
                        resolver, record, genome_build=genome_build, reference_fasta=reference_fasta
                    )
                    for record in catalog.marker_records([domain_id])
                },
            )
            for domain_id in dict.fromkeys(pair["domain"] for _, pair in pairs)
        }
    pairings = [pair_measurement(measurement, pair, genotypes[pair["domain"]]) for measurement, pair in pairs]
    supplied_analytes = {measurement["analyte"] for measurement in accepted}
    analytes_not_supplied = [
        {"analyte": pair["analyte"], "domain_id": pair["domain"]}
        for pair in measurement_catalog.MEASUREMENT_PAIRS
        if not supplied_analytes & {pair["analyte"], *measurement_catalog.alternative_analytes(pair["analyte"])}
    ]
    assessed_pairings = [row for row in pairings if "genotype_class" in row]
    result: JsonObject = {
        "capability": catalog.CAPABILITY_ID,
        "status": "completed",
        "coverage_state": "data_returned" if assessed_pairings else "in_scope_empty",
        "genome_build": genome_build,
        "pairings": pairings,
        "genotypes": list(genotypes.values()),
        "sources": measurement_catalog.cited_sources(
            [source_id for row in pairings for source_id in _row_source_ids(row)]
        ),
        "analytes_not_supplied": analytes_not_supplied,
        "refused_measurements": refused,
    }
    compared = [row for row in pairings if row["comparison"] != NOT_COMPARED]
    envelope_fields: JsonObject = {
        "operation": RELATE_MEASUREMENTS_OPERATION,
        "query_scope": {"agi_id": agi_id, "genome_build": genome_build, "analytes": sorted(supplied_analytes)},
        "personal_context": _env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        "coverage": _env._coverage(
            consulted_sources=["genomi_health_marker_measurement_catalog", "active_genome_index"]
        ),
        "observations": {
            "accepted_measurement_count": len(accepted),
            "refused_measurement_count": len(refused),
            "pairing_count": len(pairings),
            "genotype_assessed_pairing_count": len(assessed_pairings),
            "compared_pairing_count": len(compared),
        },
    }
    guidance = [_MEASUREMENT_GUIDANCE]
    if len(assessed_pairings) < len(pairings):
        guidance.append("genotype_not_assessed:do_not_report_as_predisposition_absent")
    if len(compared) < len(pairings):
        guidance.append("comparison_not_made:report_both_sides_without_comparing_them")
    if analytes_not_supplied:
        guidance.append("measurement_not_supplied:do_not_report_as_normal")
    if refused:
        guidance.append("measurement_refused_as_out_of_scope:tell_user_it_was_not_used")
    if assessed_pairings:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.SCOPED_ANSWER_ONLY,
            guidance=["measurement_beside_genotype:do_not_present_as_diagnosis_or_treatment_advice", *guidance],
            **envelope_fields,
        )
    else:
        result["evidence_envelope"] = _env.not_assessed(
            reason="no marker genotype that bears on the supplied measurements was read from this Active Genome Index",
            guidance=guidance,
            **envelope_fields,
        )
    return result


def domain_genotype(domain_id: str, observations_by_rsid: dict[str, JsonObject]) -> JsonObject:
    """The genotype class a domain's marker observations support, with the calls behind it."""

    definition = catalog.DOMAIN_DEFINITIONS[domain_id]
    genotype: JsonObject = {
        "domain_id": domain_id,
        "condition": definition["label"],
        "genotype_state": GENOTYPE_NOT_ASSESSED,
        "markers": [
            {
                "rsid": record["rsid"],
                "allele_name": record["allele_name"],
                **{
                    key: observations_by_rsid[record["rsid"]][key]
                    for key in ("call_state", "observed_genotype", "effect_allele_copies")
                    if key in observations_by_rsid[record["rsid"]]
                },
            }
            for record in catalog.marker_records([domain_id])
        ],
    }
    if definition.get("haplotype_system") == "apoe_epsilon":
        call = genotyping.apoe_epsilon_call(observations_by_rsid)
        if "diplotype" in call:
            genotype.update(
                genotype_state=GENOTYPE_CLASS_OBSERVED,
                genotype_class=call["diplotype"],
                label=f"APOE {call['diplotype']}",
                assumptions=[call["assumption"]],
            )
        else:
            genotype["not_assessed_reason"] = call["unresolved_reason"]
        return genotype

    copies = {rsid: genotyping.confident_copies(observation) for rsid, observation in observations_by_rsid.items()}
    declared = measurement_catalog.GENOTYPE_CLASSES[domain_id]
    held = [entry for entry in declared["classes"] if any(_pattern_holds(pattern, copies) for pattern in entry["when"])]
    if held:
        entry = held[0]
        genotype.update(
            {key: entry[key] for key in ("genotype_class", "label", "predisposition") if key in entry},
            genotype_state=GENOTYPE_CLASS_OBSERVED,
        )
        if declared.get("assumptions"):
            genotype["assumptions"] = list(declared["assumptions"])
    elif any(value is None for value in copies.values()):
        genotype["not_assessed_reason"] = "markers_not_genotyped"
    else:
        genotype["not_assessed_reason"] = "genotype_combination_not_declared"
    return genotype


def pair_measurement(measurement: JsonObject, pair: JsonObject, genotype: JsonObject) -> JsonObject:
    """One measurement beside one domain genotype, compared where a cited threshold supports it."""

    value, unit = measurement["compared_value"], measurement["compared_unit"]
    row: JsonObject = {
        "analyte": pair["analyte"],
        "label": measurement_catalog.ANALYTES[pair["analyte"]]["label"],
        "domain_id": pair["domain"],
        "date": measurement["date"],
        "value": measurement["value"],
        "unit": measurement["unit"],
    }
    if unit != measurement["unit"]:
        row.update(compared_value=value, compared_unit=unit)
    row.update(relation=pair["relation"], relation_source_ids=list(pair["relation_source_ids"]))
    level = None
    thresholds = [threshold for threshold in pair.get("thresholds", []) if threshold["unit"] == unit]
    if thresholds:
        evaluations = [
            {**threshold, "met": _COMPARATORS[threshold["comparator"]](value, threshold["value"])}
            for threshold in thresholds
        ]
        level = _measurement_level(evaluations)
        row.update(measurement_level=level, threshold_evaluations=evaluations)
    assessed = genotype["genotype_state"] == GENOTYPE_CLASS_OBSERVED
    if assessed:
        row.update({key: genotype[key] for key in ("genotype_class", "predisposition") if key in genotype})
    if not assessed:
        comparison, reason = NOT_COMPARED, "genotype_not_assessed"
    elif "genotype_intervals" in pair:
        row["genotype_interval"] = measurement_catalog.genotype_interval(pair, genotype["genotype_class"], unit)
        low, high = row["genotype_interval"]["low"], row["genotype_interval"]["high"]
        position = "below" if low is not None and value < low else "above" if value > high else "within"
        comparison, reason = f"measurement_{position}_interval_cited_for_genotype", None
    elif not pair.get("compares_genotype"):
        comparison, reason = NOT_COMPARED, "no_cited_threshold_links_genotype_to_measurement"
    elif genotype["predisposition"] == measurement_catalog.PREDISPOSITION_LOW_PENETRANCE:
        comparison, reason = NOT_COMPARED, "no_cited_threshold_for_low_penetrance_genotype"
    elif level == LEVEL_DIFFERS_BY_GROUP:
        comparison, reason = NOT_COMPARED, "cited_threshold_differs_by_group"
    elif level == measurement_catalog.INTERMEDIATE:
        comparison, reason = NOT_COMPARED, "measurement_between_cited_thresholds"
    else:
        comparison, reason = _THRESHOLD_COMPARISONS[(genotype["predisposition"], level)], None
    row["comparison"] = comparison
    if reason:
        row["not_compared_reason"] = reason
    return row


def _pattern_holds(pattern: dict[str, list[int | None]], copies: dict[str, int | None]) -> bool:
    return all(copies.get(rsid) in allowed for rsid, allowed in pattern.items())


def _measurement_level(evaluations: list[JsonObject]) -> str:
    """The highest level met, or that it differs between the groups the thresholds apply to."""

    levels = set()
    for group in dict.fromkeys(evaluation.get("applies_to") for evaluation in evaluations):
        met = {
            evaluation["level_when_met"]
            for evaluation in evaluations
            if evaluation.get("applies_to") == group and evaluation["met"]
        }
        if measurement_catalog.RAISED in met:
            levels.add(measurement_catalog.RAISED)
        elif measurement_catalog.INTERMEDIATE in met:
            levels.add(measurement_catalog.INTERMEDIATE)
        else:
            levels.add(measurement_catalog.NO_THRESHOLD_MET)
    return levels.pop() if len(levels) == 1 else LEVEL_DIFFERS_BY_GROUP


def _row_source_ids(row: JsonObject) -> list[str]:
    source_ids = list(row["relation_source_ids"])
    source_ids.extend(evaluation["source_id"] for evaluation in row.get("threshold_evaluations", []))
    if "genotype_interval" in row:
        source_ids.append(row["genotype_interval"]["source_id"])
    return source_ids
