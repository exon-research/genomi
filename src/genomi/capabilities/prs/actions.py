"""Address the next operation using the same sample and score evidence."""

from __future__ import annotations

from typing import Any

from ...coordinates import chromosome_key
from ...runtime.primary_sequences import PRIMARY
from ...runtime.parameters import prs as policy
from ..ancestry import policy as ancestry_policy
from . import pgs_catalog

JsonObject = dict[str, Any]


def _score_selector(score_id: str, genome_build: str, *, requires_score_dir: bool) -> JsonObject:
    # A partial action must never resolve to another score when its folder is withheld.
    if requires_score_dir:
        return {"params": {"genome_build": genome_build}, "required_params": ["score_dir"]}
    return {"params": {"genome_build": genome_build, "pgs_id": score_id}}


def reference_import(score_id: str, score_build: str, *, requires_score_dir: bool) -> JsonObject:
    return {
        "action": "import_reference_genotypes",
        "operation": "prs.import_reference_genotypes",
        **_score_selector(score_id, score_build, requires_score_dir=requires_score_dir),
    }


def _score_action(
    action: str, operation: str, agi_id: str, collected: JsonObject, *, skip_ambiguous_palindromic: bool,
    require_sequence: bool = False,
) -> JsonObject:
    selector = _score_selector(
        collected["polygenic_score"]["pgs_id"], collected["sample_qc"]["genome_build"],
        requires_score_dir=collected["requires_score_dir"],
    )
    selector["params"].update({
        "agi_id": agi_id,
        **{p.name: p.value() for p in policy.GROUPS["prs_overlap"]},
        "skip_ambiguous_palindromic": skip_ambiguous_palindromic,
    })
    if require_sequence or "reference_fasta" in collected["sample_qc"]:
        selector.setdefault("required_params", []).append("reference_fasta")
    return {"action": action, "operation": operation, **selector}


def _retry_calculation(
    agi_id: str, collected: JsonObject, *, skip_ambiguous_palindromic: bool, with_sequence: bool,
) -> JsonObject:
    # Only the initiating calculation knows the original comparison settings.
    retry = _score_action(
        "recalculate_with_reference_fasta" if with_sequence else "recalculate_after_install",
        "prs.calculate_score", agi_id, collected,
        skip_ambiguous_palindromic=skip_ambiguous_palindromic, require_sequence=with_sequence,
    )
    retry["params"].update(ancestry_policy.overlap_params(agi_id, collected["sample_qc"]["genome_build"]))
    retry["params"].update({p.name: p.value() for p in policy.GROUPS["prs_reference"]})
    return retry


def insufficient_overlap() -> list[JsonObject]:
    return [
        {"action": "check_sample_build_and_score_build"},
        {"action": "use_more_complete_or_matching_genotype_source"},
    ]


def _needs_sequence(collected: JsonObject) -> bool:
    qc = collected["sample_qc"]
    verified = qc.get("reference_fasta", {}).get("sequence_md5", {})
    available = PRIMARY.get(qc["genome_build"], {})
    for item in collected["missing_variants"]:
        if item.get("reason") != "unresolved_reference_base":
            continue
        record = item.get("record") or {}
        if (record.get("depth") or 0) <= 0:
            continue
        if (record.get("genotype_quality") or 0) <= 0 and not record.get("reference_quality_basis"):
            continue
        alleles = {item.get("effect_allele"), item.get("other_allele")}
        key = chromosome_key(item["chrom"])
        if key in available and key not in verified and len(alleles) == 2 and alleles <= {"A", "C", "G", "T"}:
            return True
    return False


def after_audit(
    agi_id: str, collected: JsonObject, *, skip_ambiguous_palindromic: bool,
    from_calculation: bool = False,
) -> list[JsonObject]:
    qc = collected["sample_qc"]
    result = [_score_action(
        "calculate_score", "prs.calculate_score", agi_id, collected,
        skip_ambiguous_palindromic=skip_ambiguous_palindromic,
    )] if qc["calculation_allowed"] else insufficient_overlap()
    if _needs_sequence(collected):
        if from_calculation:
            result.append(_retry_calculation(
                agi_id, collected, skip_ambiguous_palindromic=skip_ambiguous_palindromic, with_sequence=True,
            ))
        result.append(_score_action(
            "check_with_reference_fasta", "prs.check_score_overlap", agi_id, collected,
            skip_ambiguous_palindromic=skip_ambiguous_palindromic, require_sequence=True,
        ))
    return result


def after_calculation(
    agi_id: str, collected: JsonObject, reference: JsonObject, *,
    skip_ambiguous_palindromic: bool,
) -> list[JsonObject]:
    sample_qc = collected["sample_qc"]
    score = collected["polygenic_score"]
    actions: list[JsonObject] = []
    reference_status = reference.get("status")
    missing_library = reference.get("missing_library") if isinstance(reference.get("missing_library"), dict) else {}
    if reference_status == "requires_reference_genotypes":
        request = reference_import(
            score["pgs_id"], score["genome_build"], requires_score_dir=collected["requires_score_dir"],
        )
        if missing_library.get("install_command"):
            request["install_command"] = missing_library["install_command"]
        actions.append(request)
    elif reference_status == "requires_library_install":
        actions.append(
            {
                "action": "install_library",
                "library": missing_library.get("library"),
                "install_command": missing_library.get("install_command"),
            }
        )
    elif reference_status == "not_comparable_incomplete_sample_genotypes":
        actions.append({"action": "review_unresolved_sample_genotypes"})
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
        placement = reference["ancestry_placement"]
        if placement.get("install_command"):
            actions.append({
                "action": "install_library",
                "library": placement["library"],
                "install_command": placement["install_command"],
            })
            actions.append(_retry_calculation(
                agi_id, collected, skip_ambiguous_palindromic=skip_ambiguous_palindromic, with_sequence=False,
            ))
        else:
            actions.append({
                "action": "check_ancestry_marker_overlap",
                "operation": "ancestry.check_sample_overlap",
                "params": ancestry_policy.overlap_params(agi_id, sample_qc["genome_build"]),
            })
    if reference_status in {"requires_reference_genotypes", "requires_library_install"}:
        actions.append(_retry_calculation(
            agi_id, collected, skip_ambiguous_palindromic=skip_ambiguous_palindromic, with_sequence=False,
        ))
    if sample_qc.get("overlap_quality") in {"low", "insufficient"}:
        actions.append({"action": "use_more_complete_or_matching_genotype_source"})
    need_reference = _needs_sequence(collected)
    if need_reference:
        actions.append(_retry_calculation(
            agi_id, collected, skip_ambiguous_palindromic=skip_ambiguous_palindromic, with_sequence=True,
        ))
    actions.append(_score_action(
        "check_with_reference_fasta" if need_reference else "inspect_terms",
        "prs.check_score_overlap", agi_id, collected,
        skip_ambiguous_palindromic=skip_ambiguous_palindromic, require_sequence=need_reference,
    ))
    if pgs_catalog.is_catalog_id(score["pgs_id"]):
        actions.append({
            "action": "review_score_metadata",
            "operation": "prs.fetch_score_metadata",
            "params": {"pgs_id": score["pgs_id"]},
        })
    return actions
