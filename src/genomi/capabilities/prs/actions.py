"""Address the next operation using the same sample and score evidence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...runtime.parameters import prs as policy
from ..ancestry import policy as ancestry_policy
from . import scoring_files

JsonObject = dict[str, Any]


def _score_action(
    action: str, operation: str, agi_id: str, collected: JsonObject, *,
    explicit_directory: bool, skip_ambiguous_palindromic: bool,
) -> JsonObject:
    """Keep only the sample and settings that determine the score terms."""
    genome_build = collected["sample_qc"]["genome_build"]
    score = collected["polygenic_score"]
    params = {
        "agi_id": agi_id,
        "genome_build": genome_build,
        **{p.name: p.value() for p in policy.GROUPS["prs_overlap"]},
        "skip_ambiguous_palindromic": skip_ambiguous_palindromic,
    }
    request: JsonObject = {"action": action, "operation": operation, "params": params}
    if explicit_directory:
        # A caller-owned cache can share an ID with a different installed score.
        # Keep private paths with the caller and require the same folder again.
        by_id = scoring_files.resolve_score_cache(pgs_id=score["pgs_id"], genome_build=genome_build)
        if by_id["status"] != "installed" or Path(by_id["score_dir"]).resolve() != Path(score["score_dir"]).resolve():
            request["required_params"] = ["score_dir"]
            return request
    params["pgs_id"] = score["pgs_id"]
    return request


def insufficient_overlap() -> list[JsonObject]:
    return [
        {"action": "check_sample_build_and_score_build"},
        {"action": "use_more_complete_or_matching_genotype_source"},
    ]


def after_audit(
    agi_id: str, collected: JsonObject, *, explicit_directory: bool, skip_ambiguous_palindromic: bool,
) -> list[JsonObject]:
    if not collected["sample_qc"]["calculation_allowed"]:
        return insufficient_overlap()
    return [_score_action(
        "calculate_score", "prs.calculate_score", agi_id, collected,
        explicit_directory=explicit_directory, skip_ambiguous_palindromic=skip_ambiguous_palindromic,
    )]


def after_calculation(
    agi_id: str, collected: JsonObject, reference: JsonObject, *,
    explicit_directory: bool, skip_ambiguous_palindromic: bool,
) -> list[JsonObject]:
    sample_qc = collected["sample_qc"]
    score = collected["polygenic_score"]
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
        actions.append({
            "action": "check_ancestry_marker_overlap",
            "operation": "ancestry.check_sample_overlap",
            "params": ancestry_policy.overlap_params(agi_id, sample_qc["genome_build"]),
        })
    if sample_qc.get("overlap_quality") in {"low", "insufficient"}:
        actions.append({"action": "use_more_complete_or_matching_genotype_source"})
    actions.append(_score_action(
        "inspect_terms", "prs.check_score_overlap", agi_id, collected,
        explicit_directory=explicit_directory, skip_ambiguous_palindromic=skip_ambiguous_palindromic,
    ))
    actions.append({
        "action": "review_score_metadata",
        "operation": "prs.fetch_score_metadata",
        "params": {"pgs_id": score["pgs_id"]},
    })
    return actions
