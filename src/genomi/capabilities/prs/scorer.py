from __future__ import annotations

from collections import Counter
from math import fsum
from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...evidence import envelope as evidence_envelope
from ...runtime.liftover import liftover_preflight
from ...runtime.parameters import prs as policy
from . import accounting, harmonize, score_builds, scoring_files, source_context
from .term_export import TermExport
from .term_paging import TermSelection

JsonObject = dict[str, Any]

RAW_SCORE_GUIDANCE = "prs_raw_score:do_not_infer_absolute_risk"
RAW_SCORE_ONLY_GUIDANCE = "prs_raw_score_only:do_not_state_percentile_or_risk"
REFERENCE_GUIDANCE = {
    "completed": "prs_reference_percentile:do_not_infer_absolute_risk_or_clinical_category",
    "requires_reference_genotypes": "prs_reference_genotypes_missing:ask_user_to_import_before_stating_percentile",
    "requires_library_install": "prs_ancestry_panel_missing:ask_user_to_install_before_stating_percentile",
    "not_comparable_genotype_source_omits_reference_calls": (
        "prs_genotype_source_omits_reference_calls:do_not_state_percentile_or_risk"
    ),
    "outside_reference_retrieval_limit": "out_of_scope_for_input:choose_score_within_reference_retrieval_limit",
}


def check_score_overlap(
    agi_reader: ActiveGenomeIndexReader,
    *,
    agi_id: str,
    pgs_id: str | None = None,
    score_dir: str | Path | None = None,
    genome_build: str = "GRCh38",
    skip_ambiguous_palindromic: bool = True,
    term_status: str = "all",
    order_by: str = "score_file",
    offset: int | None = None,
    cursor: str | None = None,
    export: TermExport | None = None,
    limit: int = 10,
) -> JsonObject:
    collected = collect_score_context(
        agi_reader,
        pgs_id=pgs_id,
        score_dir=score_dir,
        genome_build=genome_build,
        skip_ambiguous_palindromic=skip_ambiguous_palindromic,
        operation="prs.check_score_overlap",
    )
    if collected.get("status") != "completed":
        return collected
    sample_qc = collected["sample_qc"]
    result = {
        "status": sample_qc["overlap_status"],
        "personal_context": {"uses_personal_dna": True},
        "polygenic_score": collected["polygenic_score"],
        "sample_qc": sample_qc,
        "score_terms": TermSelection(term_status, order_by, skip_ambiguous_palindromic).page(
            agi_reader, collected, offset=offset, limit=limit, cursor=cursor
        ),
        "limitations": source_context.limitations(),
        "next_actions": _overlap_next_actions(
            agi_id, collected, explicit_directory=bool(score_dir),
            skip_ambiguous_palindromic=skip_ambiguous_palindromic,
        ),
    }
    result["evidence_envelope"] = _prs_envelope("prs.check_score_overlap", result, collected)
    if export is not None:
        result["score_terms_export"] = export.write(agi_reader, collected, result)
    return result


def calculate_score(
    agi_reader: ActiveGenomeIndexReader,
    *,
    pgs_id: str | None = None,
    score_dir: str | Path | None = None,
    genome_build: str = "GRCh38",
    skip_ambiguous_palindromic: bool = True,
) -> JsonObject:
    collected = collect_score_context(
        agi_reader,
        pgs_id=pgs_id,
        score_dir=score_dir,
        genome_build=genome_build,
        skip_ambiguous_palindromic=skip_ambiguous_palindromic,
        operation="prs.calculate_score",
    )
    if collected.get("status") != "completed":
        return collected
    sample_qc = collected["sample_qc"]
    if not sample_qc["calculation_allowed"]:
        result = {
            "status": sample_qc["overlap_status"],
            "personal_context": {"uses_personal_dna": True},
            "polygenic_score": collected["polygenic_score"],
            "sample_qc": sample_qc,
            "score_result": None,
            "interpretation": _interpretation(collected, score_result=None),
            "limitations": source_context.limitations(),
            "next_actions": _insufficient_overlap_actions(),
        }
        result["evidence_envelope"] = _prs_envelope("prs.calculate_score", result, collected)
        return result

    from .reference_distribution import build_reference_distribution

    reference = build_reference_distribution(
        agi_reader,
        score_manifest=collected["score_manifest"],
        score_variants=collected["score_variants"],
        matched=collected["matched_variants"],
        missing=collected["missing_variants"],
        genome_build=sample_qc["genome_build"],
        min_compared_variants=policy.MIN_COMPARED_VARIANTS.value(),
    )
    score_result = _score_result(collected["matched_variants"], reference)
    score_result["unresolved_contribution_bounds"] = accounting.unresolved_bounds(collected)
    result = {
        "status": "completed",
        "personal_context": {"uses_personal_dna": True},
        "polygenic_score": collected["polygenic_score"],
        "sample_qc": sample_qc,
        "score_result": score_result,
        "interpretation": _interpretation(collected, score_result=score_result),
        "limitations": source_context.limitations(),
        "next_actions": _score_next_actions(sample_qc, collected["polygenic_score"], reference),
    }
    if isinstance(reference.get("ask_user"), dict):
        result["ask_user"] = reference["ask_user"]
    result["evidence_envelope"] = _prs_envelope("prs.calculate_score", result, collected)
    return result


def collect_score_context(
    agi_reader: ActiveGenomeIndexReader,
    *,
    pgs_id: str | None = None,
    score_dir: str | Path | None = None,
    genome_build: str = "GRCh38",
    skip_ambiguous_palindromic: bool = True,
    operation: str = "prs.calculate_score",
) -> JsonObject:
    policy.validate()
    normalized_build = score_builds.normalize_build(genome_build)
    if normalized_build not in score_builds.SUPPORTED_GENOME_BUILDS:
        result = scoring_files.unsupported_genome_build_result(normalized_build)
        _add_unsupported_genome_build_envelope(
            result,
            operation=operation,
            pgs_id=pgs_id,
            genome_build=normalized_build,
        )
        return result
    mismatch = _active_genome_index_build_mismatch(
        agi_reader,
        normalized_build,
        operation=operation,
        pgs_id=pgs_id,
    )
    if mismatch is not None:
        return mismatch
    cache = scoring_files.resolve_score_cache(pgs_id=pgs_id, score_dir=score_dir, genome_build=normalized_build)
    if cache.get("status") == "out_of_scope_for_input":
        result = dict(cache)
        _add_unsupported_genome_build_envelope(
            result,
            operation=operation,
            pgs_id=pgs_id,
            genome_build=str(result.get("genome_build") or normalized_build),
        )
        return result
    if cache.get("status") != "installed":
        result = dict(cache)
        result["personal_context"] = {"uses_personal_dna": True}
        result["evidence_envelope"] = _score_import_required_envelope(operation, result, normalized_build)
        return result

    manifest = cache["manifest"]
    score_build = score_builds.normalize_build(str(manifest.get("genome_build") or normalized_build))
    score_summary = _polygenic_score_summary(cache["score_dir"], manifest)

    score_variants = scoring_files.load_variants(cache["score_dir"])
    variants = score_variants
    original_variant_count = score_summary["variant_count"]
    lift_summary: JsonObject | None = None
    liftover_excluded: list[JsonObject] = []
    if score_build != normalized_build:
        liftover_intent = (
            f"lifting PRS score variants from {score_build} to the active sample's "
            f"{normalized_build} build so the imported score can be calculated against this AGI"
        )
        preflight = liftover_preflight(
            score_build,
            normalized_build,
            operation=operation,
            intent=liftover_intent,
            genome_build=normalized_build,
        )
        if preflight.get("status") != "available":
            return _liftover_setup_required(
                preflight,
                operation=operation,
                score=score_summary,
                score_build=score_build,
                sample_build=normalized_build,
            )
        lift_result = harmonize.lift_score_variants(
            variants, source_build=score_build, target_build=normalized_build
        )
        variants = lift_result["lifted"]
        liftover_excluded = accounting.liftover_exclusions(
            lift_result["dropped"],
            source_build=score_build,
            target_build=normalized_build,
        )
        lift_summary = {
            "source_build": score_build,
            "target_build": normalized_build,
            "lifted_variant_count": len(lift_result["lifted"]),
            "dropped_variant_count": len(lift_result["dropped"]),
            "dropped_reasons": dict(Counter(
                str(item.get("liftover_reason") or "unknown") for item in lift_result["dropped"]
            )),
            "chain": "UCSC pyliftover",
        }
    # No readiness / incompleteness handling here: open_agi has already gated
    # access (missing / incomplete -> active_genome_index_incomplete; reparse /
    # schema-too-new surfaced upstream). PRS dosage uses reference blocks when
    # available, so the operation metadata marks these results reference-aware
    # and the dispatcher stamps provisional gVCF phase-A results.
    matched: list[JsonObject] = []
    missing: list[JsonObject] = []
    excluded: list[JsonObject] = list(liftover_excluded)
    dosages = agi_reader.dosage_for_variants(
        variants,
        skip_ambiguous_palindromic=skip_ambiguous_palindromic,
    )
    for dosage in dosages:
        if dosage["status"] == "matched":
            matched.append(dosage)
        elif dosage["status"] == "excluded":
            excluded.append(dosage)
        else:
            missing.append(dosage)

    sample_qc = _sample_qc(
        genome_build=normalized_build,
        score_build=score_build,
        score_variant_count=original_variant_count,
        matched=matched,
        missing=missing,
        excluded=excluded,
        liftover=lift_summary,
    )
    sample_qc["absolute_weight_coverage"] = accounting.weight_coverage(
        sample_qc, manifest, matched, missing, excluded
    )
    return {
        "status": "completed",
        "polygenic_score": score_summary,
        "score_manifest": manifest,
        "score_variants": score_variants,
        "sample_qc": sample_qc,
        "distinct_matched_position_count": accounting.distinct_matched_positions(matched),
        "matched_variants": matched,
        "missing_variants": missing,
        "excluded_variants": excluded,
    }


def _sample_qc(
    *,
    genome_build: str,
    score_build: str,
    score_variant_count: int,
    matched: list[JsonObject],
    missing: list[JsonObject],
    excluded: list[JsonObject],
    liftover: JsonObject | None = None,
) -> JsonObject:
    matched_count = len(matched)
    missing_count = len(missing)
    excluded_count = len(excluded)
    accounted_count = matched_count + missing_count + excluded_count
    denominator = score_variant_count or 1
    overlap_fraction = matched_count / denominator
    status = _overlap_status(matched_count, overlap_fraction)
    payload: JsonObject = {
        "genome_build": genome_build,
        "score_genome_build": score_build,
        "score_variant_count": score_variant_count,
        "matched_variant_count": matched_count,
        "missing_variant_count": missing_count,
        "excluded_variant_count": excluded_count,
        "accounted_variant_count": accounted_count,
        "unaccounted_variant_count": max(score_variant_count - accounted_count, 0),
        "overaccounted_variant_count": max(accounted_count - score_variant_count, 0),
        "accounting_complete": accounted_count == score_variant_count,
        "overlap_fraction": overlap_fraction,
        "overlap_status": status,
        "calculation_allowed": status != "insufficient_overlap",
        "overlap_quality": _overlap_quality(overlap_fraction),
        "missing_reasons": dict(Counter(str(item.get("reason") or "missing") for item in missing)),
        "excluded_reasons": dict(Counter(str(item.get("reason") or "excluded") for item in excluded)),
        "note": _overlap_note(status, score_variant_count),
    }
    if liftover is not None:
        payload["liftover"] = liftover
    return payload


def _active_genome_index_build_mismatch(
    agi_reader: ActiveGenomeIndexReader,
    requested_build: str,
    *,
    operation: str,
    pgs_id: str | None,
) -> JsonObject | None:
    reader_build = str(getattr(agi_reader, "genome_build", "") or "").strip()
    if not reader_build or reader_build == "auto":
        return None
    agi_build = score_builds.normalize_build(reader_build)
    if agi_build not in score_builds.SUPPORTED_GENOME_BUILDS:
        result = scoring_files.unsupported_genome_build_result(agi_build)
        result["active_genome_index_genome_build"] = agi_build
        _add_unsupported_genome_build_envelope(
            result,
            operation=operation,
            pgs_id=pgs_id,
            genome_build=agi_build,
        )
        return result
    if agi_build == requested_build:
        return None
    result: JsonObject = {
        "status": "out_of_scope_for_input",
        "coverage_state": "out_of_scope_for_input",
        "requested_genome_build": requested_build,
        "active_genome_index_genome_build": agi_build,
        "supported_genome_builds": list(score_builds.SUPPORTED_GENOME_BUILDS),
        "personal_context": {"uses_personal_dna": True},
        "next_actions": [
            {
                "action": "use_active_genome_index_build",
                "genome_build": agi_build,
            }
        ],
    }
    result["evidence_envelope"] = evidence_envelope.not_assessed(
        operation=operation,
        reason="requested genome build conflicts with Active Genome Index metadata",
        query_scope={
            "method": "published_polygenic_score",
            "pgs_id": pgs_id,
            "requested_genome_build": requested_build,
            "active_genome_index_genome_build": agi_build,
        },
        personal_context={"uses_personal_dna": True},
        observations={
            "status": "out_of_scope_for_input",
            "requested_genome_build": requested_build,
            "active_genome_index_genome_build": agi_build,
        },
        next_actions=result["next_actions"],
        guidance=["out_of_scope_for_input:use_active_genome_index_genome_build"],
    )
    return result


def _score_result(matched: list[JsonObject], reference: JsonObject) -> JsonObject:
    return {
        "raw_weighted_score": fsum(float(item["contribution"]) for item in matched),
        "weighted_allele_count": sum(float(item["effect_allele_dosage"]) for item in matched),
        "matched_variant_count": len(matched),
        "reference_distribution": {key: value for key, value in reference.items() if key != "ask_user"},
    }


def _polygenic_score_summary(score_dir: str | Path, manifest: JsonObject) -> JsonObject:
    catalog_meta = manifest.get("pgs_catalog_metadata") if isinstance(manifest.get("pgs_catalog_metadata"), dict) else {}
    return {
        "pgs_id": manifest.get("pgs_id"),
        "name": catalog_meta.get("name") or manifest.get("scoring_file_metadata", {}).get("pgs_name"),
        "reported_trait": catalog_meta.get("reported_trait") or manifest.get("scoring_file_metadata", {}).get("reported_trait"),
        "genome_build": manifest.get("genome_build"),
        "variant_count": accounting.source_term_count(
            int(manifest["variant_count"]), manifest["skipped"], manifest["scoring_file_metadata"]
        ),
        "harmonized": manifest["coordinate_basis"] == "harmonized_pair",
        "score_dir": str(score_dir),
        "source": manifest.get("source"),
        "publication": catalog_meta.get("publication") or {},
        "ancestry_distribution": catalog_meta.get("ancestry_distribution") or {},
        "license_terms": manifest.get("scoring_file_metadata", {}).get("license"),
    }


def _overlap_status(matched_count: int, overlap_fraction: float) -> str:
    if matched_count < policy.MIN_SCORE_VARIANTS.value() or overlap_fraction < policy.MIN_OVERLAP.value():
        return "insufficient_overlap"
    if overlap_fraction < policy.MODERATE_OVERLAP.value():
        return "low_overlap"
    return "score_ready"


def _overlap_quality(overlap_fraction: float) -> str:
    if overlap_fraction < policy.MIN_OVERLAP.value():
        return "insufficient"
    if overlap_fraction >= policy.HIGH_OVERLAP.value():
        return "high"
    if overlap_fraction >= policy.MODERATE_OVERLAP.value():
        return "moderate"
    return "low"


def _overlap_note(status: str, total_count: int) -> str:
    if total_count <= 0:
        return "The imported score contains no usable terms."
    if status == "insufficient_overlap":
        return "Too few score terms matched for a raw PRS calculation."
    if status == "low_overlap":
        return "A raw score can be calculated, but overlap is low and interpretation should be cautious."
    return "The sample has enough direct overlap for a raw score calculation."


def _interpretation(collected: JsonObject, *, score_result: JsonObject | None) -> JsonObject:
    sample_qc = collected["sample_qc"]
    terms = sample_qc["matched_variant_count"]
    positions = collected["distinct_matched_position_count"]
    support = (
        f"{terms} matched score {'term' if terms == 1 else 'terms'} across "
        f"{positions} distinct {sample_qc['genome_build']} {'position' if positions == 1 else 'positions'}"
    )
    if score_result is None:
        return {
            "summary": f"With {support}, score overlap was insufficient for calculation.",
            "claim_boundary": "This is not negative evidence for disease risk.",
        }
    reference = score_result.get("reference_distribution") or {}
    if reference.get("status") == "completed":
        compared = reference["compared_variants"]["count"]
        detail = (
            f" Among {reference['adjustment']['reference_sample_count']} 1000 Genomes reference samples scored on the same "
            f"{compared} score {'term' if compared == 1 else 'terms'}, the ancestry-adjusted score is z={reference['z_score']:.2f} "
            f"(percentile {reference['percentile']:.1f}). No absolute risk or clinical category was inferred."
        )
    else:
        detail = " No percentile, absolute risk, or clinical category was inferred."
    return {
        "summary": (
            f"The raw weighted polygenic score used {support} "
            f"with {sample_qc['overlap_quality']} term overlap.{detail}"
        ),
        "claim_boundary": (
            "A percentile is a position among reference samples, not a probability of disease; "
            "clinical risk needs a validated risk model and clinical review."
        ),
    }


def _overlap_next_actions(
    agi_id: str, collected: JsonObject, *, explicit_directory: bool, skip_ambiguous_palindromic: bool,
) -> list[JsonObject]:
    """Carry only the inputs that determine this audit's full-score result."""
    if not collected["sample_qc"]["calculation_allowed"]:
        return _insufficient_overlap_actions()
    genome_build = collected["sample_qc"]["genome_build"]
    score = collected["polygenic_score"]
    params = {
        "agi_id": agi_id,
        "genome_build": genome_build,
        **{p.name: p.value() for p in policy.GROUPS["prs_overlap"]},
        "skip_ambiguous_palindromic": skip_ambiguous_palindromic,
    }
    action: JsonObject = {"action": "calculate_score", "operation": "prs.calculate_score", "params": params}
    if explicit_directory:
        # A caller-owned cache can share an ID with a different installed score.
        # Keep private paths with the caller and never silently select the latter.
        by_id = scoring_files.resolve_score_cache(pgs_id=score["pgs_id"], genome_build=genome_build)
        if by_id["status"] != "installed" or Path(by_id["score_dir"]).resolve() != Path(score["score_dir"]).resolve():
            action["required_params"] = ["score_dir"]
            return [action]
    params["pgs_id"] = score["pgs_id"]
    return [action]


def _insufficient_overlap_actions() -> list[JsonObject]:
    return [
        {"action": "check_sample_build_and_score_build"},
        {"action": "use_more_complete_or_matching_genotype_source"},
    ]


def _score_next_actions(sample_qc: JsonObject, score: JsonObject, reference: JsonObject) -> list[JsonObject]:
    actions: list[JsonObject] = []
    reference_status = reference.get("status")
    missing_library = reference.get("missing_library") if isinstance(reference.get("missing_library"), dict) else {}
    if reference_status == "requires_reference_genotypes":
        actions.append(
            {
                "action": "import_reference_genotypes",
                "operation": "prs.import_reference_genotypes",
                "params": {"pgs_id": score.get("pgs_id"), "genome_build": score.get("genome_build")},
                "install_command": missing_library.get("install_command"),
            }
        )
    elif reference_status == "requires_library_install":
        actions.append(
            {
                "action": "install_library",
                "library": missing_library.get("library"),
                "install_command": missing_library.get("install_command"),
            }
        )
    elif reference_status == "not_comparable_genotype_source_omits_reference_calls":
        actions.append({"action": "use_genotype_source_with_reference_calls"})
    elif reference_status == "outside_reference_retrieval_limit":
        actions.append(
            {
                "action": "choose_score_within_reference_retrieval_limit",
                "operation": "prs.search_scores",
                "reference_retrieval_variant_limit": reference.get("reference_retrieval_variant_limit"),
            }
        )
    elif reference_status == "ancestry_placement_unavailable":
        actions.append({"action": "check_ancestry_marker_overlap", "operation": "ancestry.check_sample_overlap"})
    if sample_qc.get("overlap_quality") in {"low", "insufficient"}:
        actions.append({"action": "use_more_complete_or_matching_genotype_source"})
    actions.append({"action": "inspect_terms", "operation": "prs.check_score_overlap", "pgs_id": score.get("pgs_id")})
    actions.append({"action": "review_score_metadata", "operation": "prs.fetch_score_metadata", "pgs_id": score.get("pgs_id")})
    return actions


def _add_unsupported_genome_build_envelope(
    result: JsonObject,
    *,
    operation: str,
    pgs_id: str | None,
    genome_build: str,
) -> None:
    result["personal_context"] = {"uses_personal_dna": True}
    result["evidence_envelope"] = evidence_envelope.not_assessed(
        operation=operation,
        reason="PRS scoring-file workflows support GRCh37/hg19 and GRCh38/hg38 genome builds.",
        query_scope={
            "method": "published_polygenic_score",
            "pgs_id": pgs_id,
            "genome_build": genome_build,
        },
        personal_context={"uses_personal_dna": True},
        coverage={
            "libraries": [],
            "consulted_sources": [],
            "unavailable_sources": [],
            "materialization": [],
        },
        observations={"supported_genome_builds": list(score_builds.SUPPORTED_GENOME_BUILDS)},
        next_actions=result.get("next_actions") or [],
        guidance=["out_of_scope_for_input:choose_supported_genome_build"],
    )


def _score_import_required_envelope(operation: str, result: JsonObject, genome_build: str) -> JsonObject:
    missing = result.get("missing_library") if isinstance(result.get("missing_library"), dict) else {}
    pgs_id = str(result.get("pgs_id") or missing.get("library") or "")
    if missing and missing.get("install_command"):
        return evidence_envelope.missing_library(
            operation=operation,
            library=pgs_id,
            library_status_payload=missing,
            query_scope={"method": "published_polygenic_score", "pgs_id": pgs_id, "genome_build": genome_build},
            personal_context={"uses_personal_dna": True},
            intent="calculating a PRS from an approved Active Genome Index",
            next_actions=result.get("next_actions") or [],
            guidance=["blocked_missing_library:ask_user_to_install"],
        )
    return evidence_envelope.not_assessed(
        operation=operation,
        reason="The requested polygenic score has not been imported into the local score cache.",
        personal_context={"uses_personal_dna": True},
        query_scope={"pgs_id": pgs_id or None, "genome_build": genome_build},
        next_actions=result.get("next_actions") or [],
    )


def _liftover_setup_required(
    preflight: JsonObject,
    *,
    operation: str,
    score: JsonObject,
    score_build: str,
    sample_build: str,
) -> JsonObject:
    result = dict(preflight)
    result["personal_context"] = {"uses_personal_dna": True}
    result["polygenic_score"] = score
    result["score_genome_build"] = score_build
    result["sample_genome_build"] = sample_build
    result["evidence_envelope"] = _liftover_setup_required_envelope(
        operation,
        result,
        score=score,
        score_build=score_build,
        sample_build=sample_build,
    )
    return result


def _liftover_setup_required_envelope(
    operation: str,
    result: JsonObject,
    *,
    score: JsonObject,
    score_build: str,
    sample_build: str,
) -> JsonObject:
    missing = result.get("missing_library") if isinstance(result.get("missing_library"), dict) else {}
    if missing and missing.get("install_command"):
        library = str(missing.get("library") or "liftover")
        return evidence_envelope.missing_library(
            operation=operation,
            library=library,
            library_status_payload=missing,
            query_scope={
                "method": "published_polygenic_score",
                "pgs_id": score.get("pgs_id"),
                "score_genome_build": score_build,
                "sample_genome_build": sample_build,
            },
            personal_context={"uses_personal_dna": True},
            intent=str(result.get("intent") or "lifting PRS score variants between genome builds"),
            next_actions=result.get("next_actions") or [],
            notes=[str(result.get("reason") or "liftover_setup_unavailable")],
            guidance=["blocked_missing_library:ask_user_to_install"],
        )
    return evidence_envelope.not_assessed(
        operation=operation,
        reason=str(result.get("reason") or "Liftover setup is unavailable."),
        personal_context={"uses_personal_dna": True},
        query_scope={
            "method": "published_polygenic_score",
            "pgs_id": score.get("pgs_id"),
            "score_genome_build": score_build,
            "sample_genome_build": sample_build,
        },
        next_actions=result.get("next_actions") or [],
    )


def _prs_envelope(operation: str, result: JsonObject, collected: JsonObject) -> JsonObject:
    sample_qc = collected["sample_qc"]
    score = collected["polygenic_score"]
    score_result = result.get("score_result") if isinstance(result.get("score_result"), dict) else {}
    reference = score_result.get("reference_distribution") if isinstance(score_result.get("reference_distribution"), dict) else {}
    query_scope = {"method": "published_polygenic_score", "pgs_id": score.get("pgs_id"), "genome_build": sample_qc.get("genome_build")}
    score_library = {"library": str(score.get("pgs_id") or "local_prs_score"), "state": "installed"}
    observations: JsonObject = {
        "overlap_unit": "additive_score_term",
        "score_variant_count": sample_qc["score_variant_count"],
        "matched_variant_count": sample_qc["matched_variant_count"],
        "min_score_variants": policy.MIN_SCORE_VARIANTS.value(),
        "distinct_matched_position_count": collected["distinct_matched_position_count"],
        "overlap_fraction": sample_qc["overlap_fraction"],
    }
    if result.get("status") == "completed" or operation == "prs.check_score_overlap":
        libraries = [score_library]
        consulted = ["local_active_genome_index", "local_prs_score_cache"]
        guidance = RAW_SCORE_GUIDANCE
        if operation == "prs.check_score_overlap":
            page = result["score_terms"]
            query_scope.update({key: page[key] for key in ("term_status", "order_by", "offset")})
            observations.update({
                "overlap_status": sample_qc["overlap_status"],
                "selected_term_count": page["total"],
                "returned_term_count": len(page["rows"]),
            })
            guidance = "prs_overlap_assessed:report_coverage_without_inferring_risk"
        if reference:
            observations["reference_distribution_status"] = reference.get("status")
            guidance = REFERENCE_GUIDANCE.get(str(reference.get("status")), RAW_SCORE_ONLY_GUIDANCE)
        if reference.get("status") == "completed":
            observations["z_score"] = reference.get("z_score")
            observations["percentile"] = reference.get("percentile")
            observations["compared_variant_fraction"] = reference["compared_variants"]["fraction_of_score_variants"]
            observations["development_population_relative_distance"] = reference["development_population_distance"].get(
                "relative_distance"
            )
            ancestry_library = str(reference["ancestry_placement"]["library"])
            libraries.extend(
                [
                    {"library": f"prs-reference-genotypes:{score.get('pgs_id')}", "state": "installed"},
                    {"library": ancestry_library, "state": "installed"},
                ]
            )
            consulted.extend(["prs_reference_genotype_cache", ancestry_library])
        envelope = evidence_envelope.evidence_present(
            operation=operation,
            query_scope=query_scope,
            personal_context={"uses_personal_dna": True},
            coverage={
                "libraries": libraries,
                "consulted_sources": consulted,
                "unavailable_sources": [],
                "materialization": [],
            },
            observations=observations,
            answer_readiness=evidence_envelope.SCOPED_ANSWER_ONLY,
            next_actions=result.get("next_actions") or [],
            guidance=[guidance],
        )
        missing_library = reference.get("missing_library")
        if isinstance(missing_library, dict):
            envelope["coverage"]["libraries"].append(
                {
                    **{key: missing_library[key] for key in ("library", "title", "install_command", "helps") if missing_library.get(key)},
                    "state": "missing",
                }
            )
        return envelope
    return evidence_envelope.not_assessed(
        operation=operation,
        reason=str(sample_qc.get("note") or result.get("message") or "PRS score was not assessed."),
        query_scope=query_scope,
        personal_context={"uses_personal_dna": True},
        coverage={
            "libraries": [score_library],
            "consulted_sources": ["local_active_genome_index", "local_prs_score_cache"],
            "unavailable_sources": [],
            "materialization": [],
        },
        observations={
            **observations,
            "missing_variant_count": sample_qc.get("missing_variant_count"),
            "excluded_variant_count": sample_qc.get("excluded_variant_count"),
            "overlap_status": sample_qc.get("overlap_status"),
        },
        next_actions=result.get("next_actions") or [],
        guidance=["insufficient_overlap:use_more_complete_or_matching_genotype_source"],
    )
