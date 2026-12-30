"""Where one person's polygenic score sits among reference samples.

The reference samples are scored on exactly the variants the person was scored
on, so the comparison is like for like. The score's dependence on ancestry is
removed by regressing its mean and variance on the reference panel's principal
components (the continuous adjustment of Khera 2019 / Khan 2022), and the
person is placed with the same model at their own projected coordinates. The
nearest reference group is reported beside it as a second reading. The output
is a position in a reference distribution: never an absolute risk, never a
clinical category.
"""

from __future__ import annotations

from itertools import chain
from math import frexp, fsum, isfinite, ldexp
from typing import Any

import numpy as np

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...active_genome_index.record_kinds import RECORD_KIND_ARRAY_CALL, RECORD_KIND_REFERENCE_BLOCK
from ..ancestry import pca as ancestry_pca
from ...runtime.libraries import manager as library_manager
from ...runtime.libraries import reference_genotypes as panel_genotypes
from ...runtime.parameters import prs as policy
from . import accounting, reference_genotypes

JsonObject = dict[str, Any]

ADJUSTMENT_METHOD = "regression_of_reference_score_mean_and_variance_on_ancestry_principal_components"
PERCENTILE_BASIS = "rank_among_ancestry_adjusted_reference_scores"
DISTANCE_METRIC = "sample_weighted_euclidean_distance_to_development_group_centroids_in_reference_pca_space"
# PGS Catalog broad ancestry categories that a 1000 Genomes superpopulation represents.
DEVELOPMENT_ANCESTRY_REFERENCE_GROUPS = {
    "european": "EUR",
    "east asian": "EAS",
    "south asian": "SAS",
    "african american or afro-caribbean": "AFR",
    "african unspecified": "AFR",
    "sub-saharan african": "AFR",
    "hispanic or latin american": "AMR",
}


def build_reference_distribution(
    agi_reader: ActiveGenomeIndexReader,
    *,
    score_manifest: JsonObject,
    requires_score_dir: bool,
    score_variants: list[JsonObject],
    matched: list[JsonObject],
    missing: list[JsonObject],
    excluded: list[JsonObject],
    genome_build: str,
    min_compared_variants: int,
) -> JsonObject:
    """The person's place in the reference distribution, or the typed state that blocks it."""

    if score_manifest.get("skipped"):
        # The coefficient mass of omitted terms is unknown. A panel matched
        # only to imported rows cannot establish coverage of this score.
        return {"status": "incomplete_scoring_file"}
    score_id = str(score_manifest.get("pgs_id") or "")
    score_build = str(score_manifest.get("genome_build") or genome_build)
    # A gVCF explicitly selects these intervals on the basis of a reference
    # genotype. Removing them from every comparator does not remove that bias.
    # This remains true if other reference blocks could be resolved.
    unresolved = sum(
        (item.get("record") or {}).get("record_kind") == RECORD_KIND_REFERENCE_BLOCK
        for item in chain(missing, excluded)
    )
    if unresolved:
        return {
            "status": "not_comparable_unresolved_reference_blocks",
            "matched_variant_count": len(matched),
            "unresolved_reference_term_count": unresolved,
        }
    if _missing_genotypes_depend_on_genotype(matched, missing):
        return {
            "status": "not_comparable_genotype_source_omits_reference_calls",
            "matched_variant_count": len(matched),
            "variants_without_a_record_count": sum(1 for item in missing if item.get("reason") == "no_record_at_locus"),
        }
    if len(score_variants) > panel_genotypes.VARIANT_LIMIT:
        return {
            "status": "outside_reference_retrieval_limit",
            "coverage_state": "out_of_scope_for_input",
            "score_variant_count": len(score_variants),
            "reference_retrieval_variant_limit": panel_genotypes.VARIANT_LIMIT,
        }
    inputs = reference_genotypes._panel_inputs(
        score_variants, score_build=score_build, score_id=score_id, operation="prs.calculate_score",
    )
    if isinstance(inputs, dict):
        return {key: inputs[key] for key in ("status", "reason", "missing_library", "ask_user") if key in inputs}
    digest, _ = inputs
    panel = {
        "score_id": score_id, "genome_build": score_build, "variants_digest": digest,
        "requires_score_dir": requires_score_dir,
    }
    cache_state = library_manager.prs_reference_genotypes_status(**panel)
    if not cache_state["installed"]:
        request = library_manager.prs_reference_genotypes_missing_request(**panel)
        return {
            "status": "requires_reference_genotypes",
            "missing_library": request["missing_library"],
            "ask_user": request["ask_user"],
        }
    # A reference call outside the comparison does not establish coverage
    # inside it. Include the unresolved sample rows in this lookup too. A
    # policy exclusion or a failed coordinate transfer precedes observation
    # of the sample and therefore cannot select on its genotype.
    unknown = [
        term for term in chain(missing, excluded)
        if not term.get("liftover_reason")
        and term.get("reason") != "ambiguous_palindromic_unharmonized"
        and term["effect_weight"] != 0
    ]
    cached = library_manager.load_prs_reference_genotypes(
        score_id=score_id,
        genome_build=score_build,
        variants_digest=digest,
        variant_indexes=[int(item["variant_index"]) for item in chain(matched, unknown)],
    )
    compared = [item for item in matched if int(item["variant_index"]) in cached["dosages"]]
    # The panel and the sample can map a score term to different contigs.
    # Check sample coordinates and ploidy on the exact set being compared.
    non_diploid = sum(term["ploidy"] != 2 for term in compared)
    non_autosomal = sum(str(term["chrom"]).removeprefix("chr") not in panel_genotypes.PANEL_CONTIGS for term in compared)
    if non_diploid or non_autosomal:
        return {
            "status": "outside_diploid_autosomal_scope",
            "coverage_state": "out_of_scope_for_input",
            "non_diploid_term_count": non_diploid,
            "non_autosomal_term_count": non_autosomal,
        }
    unobserved = sum(int(term["variant_index"]) in cached["dosages"] for term in unknown)
    if unobserved:
        return {
            "status": "not_comparable_incomplete_sample_genotypes",
            "matched_variant_count": len(matched),
            "matched_in_panel_count": len(compared),
            "unresolved_in_panel_count": unobserved,
        }
    compared_variants = _compared_variants(compared, matched, score_variants)
    reference_panel = reference_genotypes.reference_summary(
        panel_genotypes.manifest(score_id, score_build, variants_digest=digest)
    )
    if not compared:
        return {
            "status": "no_compared_variants",
            "coverage_state": "in_scope_empty",
            "compared_variants": compared_variants,
            "reference_panel": reference_panel,
        }
    if len(compared) < min_compared_variants:
        return {
            "status": "insufficient_compared_variants",
            "compared_variants": compared_variants,
            "minimum_compared_variant_count": min_compared_variants,
            "reference_panel": reference_panel,
        }

    placement = ancestry_pca.place_sample_among_reference(agi_reader, genome_build=genome_build)
    if placement["status"] == "panel_not_installed":
        library = str(placement["reference_panel"]["library"])
        request = library_manager.missing_request(
            library,
            intent="placing the genome among 1000 Genomes reference samples so the polygenic score can be adjusted for ancestry",
            operation="prs.calculate_score",
            genome_build=genome_build,
        )
        return {
            "status": "requires_library_install",
            "missing_library": request["missing_library"],
            "ask_user": request["ask_user"],
        }
    ancestry_placement = _ancestry_placement_summary(placement)
    if placement["status"] != "completed":
        return {"status": "ancestry_placement_unavailable", "ancestry_placement": ancestry_placement}

    reference = _labelled_reference_samples(cached["samples"], placement["reference_samples"])
    # At least one principal component is required for ancestry adjustment.
    minimum_samples = max(policy.MIN_REFERENCE_SAMPLES.value(), policy.SAMPLES_PER_COMPONENT.value())
    if len(reference["labels"]) < minimum_samples:
        return {
            "status": "insufficient_reference_samples",
            "reference_sample_count": len(reference["labels"]),
            "minimum_reference_sample_count": minimum_samples,
            "reference_panel": reference_panel,
        }
    weights = np.asarray([float(item["effect_weight"]) for item in compared], dtype=float)
    dosage_rows = np.vstack([cached["dosages"][int(item["variant_index"])] for item in compared])
    labelled = dosage_rows[:, reference["columns"]]
    personal = np.asarray([item["effect_allele_dosage"] for item in compared])
    # A term shared by the person and every comparator translates all
    # scores equally. Remove it before rounding can erase smaller differences.
    varying = (labelled.min(axis=1) != personal) | (labelled.max(axis=1) != personal)
    overflow = {"status": "score_arithmetic_overflow", "compared_variants": compared_variants}
    try:
        # A term outside the panel can cancel a large sum in the full score.
        person_score = accounting.contribution_sum(compared)
        varying_score = accounting.contribution_sum([item for item, keep in zip(compared, varying, strict=True) if keep])
        reference_scores, scaled_person_score = _comparison_scores(
            weights[varying], labelled[varying], varying_score,
        )
    except OverflowError:
        return overflow
    person_coordinates = np.asarray(placement["component_scores"], dtype=float)

    adjusted = ancestry_adjusted_position(
        person_score=scaled_person_score,
        person_coordinates=person_coordinates,
        reference_scores=reference_scores,
        reference_coordinates=reference["coordinates"],
    )
    if adjusted is None:
        return {
            "status": "reference_scores_do_not_vary",
            "compared_variants": compared_variants,
            "reference_panel": reference_panel,
        }
    if not isfinite(adjusted["z_score"]):
        return overflow
    result: JsonObject = {
        "status": "completed",
        "coverage_state": "data_returned",
        "z_score": adjusted["z_score"],
        "percentile": adjusted["percentile"],
        "percentile_basis": PERCENTILE_BASIS,
        "adjustment": {
            "method": ADJUSTMENT_METHOD,
            "principal_component_count": adjusted["principal_component_count"],
            "reference_sample_count": len(reference["labels"]),
        },
        "compared_variants": {**compared_variants, "person_score": person_score},
        "reference_panel": reference_panel,
        "ancestry_placement": ancestry_placement,
        "development_population_distance": development_population_distance(
            score_manifest,
            person_coordinates=person_coordinates,
            reference_coordinates=reference["coordinates"],
            reference_labels=reference["labels"],
        ),
    }
    nearest = nearest_reference_group_position(
        placement["nearest_reference_groups"],
        person_score=scaled_person_score,
        reference_scores=reference_scores,
        reference_labels=reference["labels"],
    )
    if nearest is not None:
        if not isfinite(nearest.get("z_score", 0.0)):
            return overflow
        result["nearest_reference_group"] = nearest
    return result


def _comparison_scores(
    weights: np.ndarray, dosages: np.ndarray, person_score: float,
) -> tuple[np.ndarray, float]:
    """Fit and rank in common power-of-two units while retaining the original score for reporting."""
    def panel_scores(coefficients: np.ndarray) -> np.ndarray:
        # Match contribution_sum's reduction so identical genotypes tie in every BLAS implementation.
        return np.fromiter(
            (fsum((coefficients * column).tolist()) for column in dosages.T), dtype=float, count=dosages.shape[1]
        )

    shift = 0
    try:
        with np.errstate(over="raise"):
            scores = panel_scores(weights)
    except (OverflowError, FloatingPointError):
        _, shift = frexp(float(np.max(np.abs(weights))))
        scores = panel_scores(np.ldexp(weights, -shift))
    # The variance floor and log link need a consistent scale. Use actual
    # scores so a large coefficient at zero dosage cannot hide variation.
    _, exponent = frexp(float(np.max(np.abs(scores))))
    return np.ldexp(scores, -exponent), ldexp(person_score, -shift - exponent)


def ancestry_adjusted_position(
    *,
    person_score: float,
    person_coordinates: np.ndarray,
    reference_scores: np.ndarray,
    reference_coordinates: np.ndarray,
) -> JsonObject | None:
    """z-score and percentile after removing the score's dependence on ancestry coordinates.

    Returns None when the reference scores do not vary, so no position exists.
    """

    sample_count = int(reference_scores.shape[0])
    component_count = max(1, min(reference_coordinates.shape[1], sample_count // policy.SAMPLES_PER_COMPONENT.value()))
    # Fit only the reference rows. Predict all rows with the same reduction,
    # including the person, so identical inputs remain tied after adjustment.
    coordinates = np.vstack((reference_coordinates[:, :component_count], person_coordinates[:component_count]))
    rows = np.column_stack((np.ones(sample_count + 1), coordinates))
    design = rows[:-1]
    mean_coefficients, *_ = np.linalg.lstsq(design, reference_scores, rcond=None)
    residuals = np.append(reference_scores, person_score) - np.sum(rows * mean_coefficients, axis=1)
    squared_reference_residuals = residuals[:-1] ** 2
    overall_variance = float(np.mean(squared_reference_residuals))
    if not np.isfinite(overall_variance) or overall_variance <= 1e-18 * max(1.0, float(np.mean(reference_scores**2))):
        return None
    variance_coefficients = _fit_log_variance(design, squared_reference_residuals, overall_variance)
    variance = np.exp(np.clip(np.sum(rows * variance_coefficients, axis=1), -50.0, 50.0))
    adjusted = residuals / np.sqrt(variance)
    person_z = float(adjusted[-1])
    return {
        "z_score": person_z,
        "percentile": _rank_percentile(person_z, adjusted[:-1]),
        "principal_component_count": component_count,
    }


def nearest_reference_group_position(
    nearest_reference_groups: list[JsonObject],
    *,
    person_score: float,
    reference_scores: np.ndarray,
    reference_labels: list[str],
) -> JsonObject | None:
    """The same score read against the single nearest reference superpopulation."""

    nearest = next(
        (group for group in nearest_reference_groups if group.get("group_type") == "superpopulation"),
        None,
    )
    if nearest is None:
        return None
    label = str(nearest["label"])
    members = np.asarray([item == label for item in reference_labels], dtype=bool)
    group_scores = reference_scores[members]
    if group_scores.shape[0] < policy.MIN_GROUP_SAMPLES.value():
        return {
            "label": label,
            "group_type": "superpopulation",
            "status": "insufficient_reference_group_samples",
            "reference_sample_count": int(group_scores.shape[0]),
            "minimum_reference_sample_count": policy.MIN_GROUP_SAMPLES.value(),
        }
    # The rounded mean of identical floats can differ from every entry.
    if np.all(group_scores == group_scores[0]):
        return None
    spread = float(np.std(group_scores))
    if spread <= 0:
        return None
    return {
        "label": label,
        "group_type": "superpopulation",
        "label_scope": "1000 Genomes reference-panel population label",
        "reference_sample_count": int(group_scores.shape[0]),
        "z_score": float((person_score - float(np.mean(group_scores))) / spread),
        "percentile": _rank_percentile(person_score, group_scores),
    }


def development_population_distance(
    score_manifest: JsonObject,
    *,
    person_coordinates: np.ndarray,
    reference_coordinates: np.ndarray,
    reference_labels: list[str],
) -> JsonObject:
    """How far the person sits from the reference groups that stand for the score's development samples."""

    sample_sets = _development_sample_sets(score_manifest)
    if not any(row["ancestry_broad"] for row in sample_sets):
        return {"status": "development_ancestry_not_reported"}
    if any(row["sample_number"] is None for row in sample_sets):
        return {"status": "incomplete_development_sample_counts", "development_samples": sample_sets}
    labels = np.asarray(reference_labels)
    available = set(reference_labels)
    weights: dict[str, int] = {}
    for sample_set in sample_sets:
        group = sample_set.get("reference_group")
        if group in available:
            weights[group] = weights.get(group, 0) + sample_set["sample_number"]
    total = sum(weights.values())
    if not weights or total <= 0:
        return {"status": "development_ancestry_not_represented_in_reference_panel", "development_samples": sample_sets}
    all_samples = sum(sample_set["sample_number"] for sample_set in sample_sets)
    shares = {group: weight / total for group, weight in sorted(weights.items())}
    centroids = {group: reference_coordinates[labels == group].mean(axis=0) for group in shares}

    def weighted_distance(points: np.ndarray) -> np.ndarray:
        distances = np.zeros(points.shape[0], dtype=float)
        for group, share in shares.items():
            distances += share * np.linalg.norm(points - centroids[group], axis=1)
        return distances

    reference_distances = weighted_distance(reference_coordinates)
    person_distance = float(weighted_distance(person_coordinates.reshape(1, -1))[0])
    in_development_groups = np.isin(labels, list(shares))
    development_distances = reference_distances[in_development_groups]
    typical = float(np.median(development_distances))
    scale = typical if typical > 0 else 1.0
    return {
        "status": "completed",
        "metric": DISTANCE_METRIC,
        "development_samples": sample_sets,
        "development_reference_groups": [{"label": group, "sample_share": share} for group, share in shares.items()],
        "represented_development_sample_fraction": total / all_samples,
        "distance": person_distance,
        "typical_distance_within_development_reference_groups": typical,
        "relative_distance": person_distance / scale,
        "development_reference_samples_closer_fraction": float(np.mean(development_distances < person_distance)),
        "reference_group_relative_distances": [
            {
                "label": group,
                "median_relative_distance": float(np.median(reference_distances[labels == group]) / scale),
            }
            for group in sorted(available)
        ],
    }


def _development_sample_sets(score_manifest: JsonObject) -> list[JsonObject]:
    metadata = score_manifest.get("pgs_catalog_metadata")
    distribution = metadata.get("ancestry_distribution") if isinstance(metadata, dict) else None
    if not isinstance(distribution, dict):
        return []
    sample_sets: list[JsonObject] = []
    for stage, key in (("variant_association_gwas", "development"), ("score_training", "training")):
        rows = distribution.get(key)
        if not isinstance(rows, list):
            continue
        for sample_set in rows:
            if not isinstance(sample_set, dict):
                continue
            ancestry = str(sample_set.get("ancestry_broad") or "").strip()
            count = sample_set.get("sample_number")
            if isinstance(count, str) and count.isascii() and count.isdecimal() and len(count) <= 19:
                count = int(count)
            entry: JsonObject = {
                "stage": stage,
                "ancestry_broad": ancestry or None,
                "sample_number": count if type(count) is int and count > 0 else None,
            }
            group = DEVELOPMENT_ANCESTRY_REFERENCE_GROUPS.get(ancestry.lower())
            if group:
                entry["reference_group"] = group
            sample_sets.append(entry)
    return sample_sets


def _fit_log_variance(design: np.ndarray, squared_residuals: np.ndarray, overall_variance: float) -> np.ndarray:
    """Gamma regression with a log link of squared residuals on the design, by iterated least squares."""

    constant = np.zeros(design.shape[1], dtype=float)
    constant[0] = np.log(overall_variance)
    coefficients = constant.copy()
    for _ in range(50):
        linear = np.clip(design @ coefficients, -50.0, 50.0)
        fitted = np.exp(linear)
        working = linear + (squared_residuals - fitted) / fitted
        updated, *_ = np.linalg.lstsq(design, working, rcond=None)
        if not np.all(np.isfinite(updated)):
            return constant
        converged = float(np.max(np.abs(updated - coefficients))) < 1e-8
        coefficients = updated
        if converged:
            return coefficients
    return constant


def _rank_percentile(value: float, reference_values: np.ndarray) -> float:
    """Count exact ties at half weight. Distinct representable scores retain their order."""

    below = float(np.sum(reference_values < value))
    equal = float(np.sum(reference_values == value))
    return 100.0 * (below + 0.5 * equal + 0.5) / (float(reference_values.shape[0]) + 1.0)


def _labelled_reference_samples(panel_samples: list[str], placement_samples: list[JsonObject]) -> JsonObject:
    """Reference samples that have both genotypes and a population-labelled PCA position."""

    column_by_sample = {sample_id: index for index, sample_id in enumerate(panel_samples)}
    columns: list[int] = []
    labels: list[str] = []
    coordinates: list[list[float]] = []
    for record in placement_samples:
        label = str(record.get("superpopulation") or "").strip()
        column = column_by_sample.get(str(record.get("sample_id") or ""))
        if column is None or not label or label.lower() == "unknown":
            continue
        columns.append(column)
        labels.append(label)
        coordinates.append([float(value) for value in record.get("scores") or []])
    return {
        "columns": np.asarray(columns, dtype=int),
        "labels": labels,
        "coordinates": np.asarray(coordinates, dtype=float) if coordinates else np.empty((0, 0)),
    }


def _compared_variants(compared: list[JsonObject], matched: list[JsonObject], score_variants: list[JsonObject]) -> JsonObject:
    total_weight = fsum(abs(float(variant["effect_weight"])) for variant in score_variants)
    compared_weight = fsum(abs(float(item["effect_weight"])) for item in compared)
    return {
        "count": len(compared),
        "fraction_of_score_variants": len(compared) / len(score_variants) if score_variants else 0.0,
        "fraction_of_score_absolute_weight": compared_weight / total_weight if total_weight > 0 else 0.0,
        "matched_in_genome_not_in_reference_panel_count": len(matched) - len(compared),
    }


def _ancestry_placement_summary(placement: JsonObject) -> JsonObject:
    sample_qc = placement.get("sample_qc") or {}
    panel = placement.get("reference_panel") or {}
    return {
        "status": placement.get("status"),
        "reference_panel": panel.get("panel_id"),
        "library": panel.get("library"),
        **({"install_command": sample_qc["install_command"]} if sample_qc.get("install_command") else {}),
        "usable_marker_fraction": sample_qc.get("overlap_fraction"),
        "marker_overlap_quality": sample_qc.get("marker_overlap_quality"),
    }


def _missing_genotypes_depend_on_genotype(matched: list[JsonObject], missing: list[JsonObject]) -> bool:
    """True when the genome source lists only sites that differ from the reference.

    Such a source has no record where the person is homozygous reference, so the
    variants it does match are selected by the person's own genotype and cannot
    be compared with reference samples scored on the same variants.
    """

    if not any(item.get("reason") == "no_record_at_locus" for item in missing):
        return False
    return not any(_records_reference_genotype(item.get("record") or {}) for item in matched)


def _records_reference_genotype(record: JsonObject) -> bool:
    """True for a record that states a genotype regardless of whether it differs from the reference."""

    if record.get("record_kind") in {RECORD_KIND_REFERENCE_BLOCK, RECORD_KIND_ARRAY_CALL}:
        return True
    alleles = str(record.get("genotype") or "").replace("|", "/").split("/")
    return bool(alleles) and all(allele == "0" for allele in alleles)
