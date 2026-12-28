from __future__ import annotations

from collections import Counter
from typing import Any

from ...runtime.parameters.evidence import COMMON_AF, RARE_AF
from ...runtime.parameters.observations import DEPTH, GQ
from ...active_genome_index.array_genotypes import called_genotype_tokens
from .candidate_records import (
    _candidate_tags,
    _clinvar_triage_score,
    low_penetrance,
    review_state,
)
from .constants import (
    CANDIDATE_EVIDENCE_GROUPS,
    CANDIDATE_EVIDENCE_GROUP_DESCRIPTIONS,
    CLINVAR_CANDIDATE_BUCKETS,
    CLINVAR_CANDIDATE_BUCKET_DESCRIPTIONS,
    DEFAULT_CANDIDATE_EVIDENCE_GROUPS,
    candidate_evidence_group_choices,
)
from .candidate_calls import sample_identifiers
from .helpers import (
    _optional_int_value,
    _ordered_unique,
)
from .clinvar_match_provenance import (
    MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE,
)
from .population import (
    _population_freshness_summary,
    summarize_population_frequency,
)



def _build_candidate(
    group: dict[str, Any],
    *,
    population_query: dict[str, Any] | None,
    latest_support: dict[str, Any] | None,
) -> dict[str, Any]:
    match_provenance = group["match_provenance"]
    clinvar_records = group["clinvar"]["records"]
    tags = _candidate_tags(clinvar_records)
    population_evidence = _candidate_population_evidence(population_query)
    tags = _with_population_tags(tags, population_evidence)
    clinvar_triage_score = _clinvar_triage_score(clinvar_records)
    genotype_support = _candidate_private_genotype_support(latest_support, checked=population_query is not None)
    if match_provenance.get("sample_call_state") in {"discordant", "multiple_samples", "unresolved"}:
        genotype_support = {
            **_candidate_unclassified_genotype_support(match_provenance["sample_call_state"]),
            "source": "matched_sample_calls",
            "support_status": "unknown",
            "stored_support": genotype_support["stored_support"],
        }
    candidate = {
        **group,
        "genotype_support": genotype_support,
        "population_evidence": population_evidence,
        "tags": tags,
        "clinvar_triage_score": clinvar_triage_score,
        "decision_points": _candidate_decision_points(
            tags,
            population_evidence,
            genotype_support,
            match_provenance=match_provenance,
        ),
    }
    return candidate


def _normalize_candidate_evidence_groups(evidence_groups: list[str] | None) -> list[str]:
    requested = evidence_groups if evidence_groups is not None else DEFAULT_CANDIDATE_EVIDENCE_GROUPS
    valid = set(candidate_evidence_group_choices())
    normalized: list[str] = []
    for group in requested:
        group = group.strip()
        if group not in valid:
            raise ValueError(
                f"unknown evidence group {group!r}; expected one of {', '.join(candidate_evidence_group_choices())}"
            )
        if group not in normalized:
            normalized.append(group)
    if not normalized:
        return list(DEFAULT_CANDIDATE_EVIDENCE_GROUPS)
    return normalized


def _candidate_inventory_sort_key(candidate: dict[str, Any]) -> tuple[int, int, str, int, str, str]:
    variant = _candidate_query_allele(candidate)
    return (
        -int(candidate["clinvar_triage_score"]),
        # At equal ClinVar evidence strength, two observed copies come first.
        0 if _is_homozygous_alternate_genotype(candidate["variant"].get("genotype")) else 1,
        str(variant.get("chrom")),
        int(variant.get("pos") or 0),
        str(variant.get("ref")),
        str(variant.get("alt")),
    )


def _candidate_population_evidence(query: dict[str, Any] | None) -> dict[str, Any]:
    if query is None:
        return {
            "status": "not_checked",
            "reason": "no evidence DB was provided",
            "freshness": {
                "status": "not_checked",
                "latest_upstream_checked": False,
                "note": "No evidence DB was provided, so no population-frequency source was checked.",
            },
        }
    records = query["records"]
    if not records:
        return {
            "status": "missing",
            "query": query["query"],
            "record_count": 0,
            "freshness": _population_freshness_summary([]),
        }
    summary = summarize_population_frequency(query)
    return {
        "status": "present",
        "query": query["query"],
        "record_count": summary["record_count"],
        "max_global_allele_frequency": _max_global_allele_frequency(summary["global_rows"]),
        "max_allele_frequency": (
            summary["max_allele_frequency_record"] or {}
        ).get("allele_frequency"),
        "global_rows": summary["global_rows"],
        "homozygote_row_count": summary["homozygote_row_count"],
        "source_counts": summary["source_counts"],
        "freshness": summary["freshness"],
    }


def _candidate_population_tags(population_evidence: dict[str, Any]) -> list[str]:
    status = population_evidence["status"]
    if status == "present":
        tags = ["population_evidence_present"]
        max_global_af = population_evidence.get("max_global_allele_frequency")
        homozygote_rows = int(population_evidence.get("homozygote_row_count") or 0)
        if max_global_af is not None and max_global_af >= COMMON_AF.value():
            tags.append("population_frequency_common")
        if max_global_af is not None and max_global_af <= RARE_AF.value() and homozygote_rows == 0:
            tags.append("population_frequency_rare")
        if homozygote_rows:
            tags.append("population_homozygotes_present")
        return tags
    if status == "missing":
        return ["needs_public_population_evidence"]
    return ["population_evidence_not_checked"]


def _with_population_tags(tags: list[str], population_evidence: dict[str, Any]) -> list[str]:
    combined = list(tags)
    combined.extend(_candidate_population_tags(population_evidence))
    tag_set = set(combined)
    disease_like = bool({"clinvar_strict_p_lp", "clinvar_low_penetrance", "clinvar_conflicting"} & tag_set)
    if disease_like and {"population_frequency_common", "population_homozygotes_present"} & tag_set:
        combined.append("population_frequency_context_needed")
    return sorted(set(combined))


def _max_global_allele_frequency(global_rows: list[dict[str, Any]]) -> float | None:
    values = [
        row.get("allele_frequency")
        for row in global_rows
        if row.get("allele_frequency") is not None
    ]
    return max(values) if values else None


def _record_buckets(record: dict[str, Any], candidate: dict[str, Any]) -> list[str]:
    """Assign classification buckets only when the record itself supports them."""
    groups = record["evidence_groups"]
    buckets = []
    if "clinvar_p_lp" in groups:
        if review_state(record["review_status"]) == "high":
            buckets.append("clinvar_p_lp_high_review")
        else:
            buckets.append("clinvar_p_lp_low_or_missing_review")
        if "population_frequency_context_needed" in candidate["tags"]:
            buckets.append("clinvar_p_lp_population_context_needed")
        if low_penetrance(record):
            buckets.append("low_penetrance_or_carrier_context")
        if _is_heterozygous_genotype(candidate["variant"].get("genotype")):
            buckets.append("heterozygous_p_lp_context_needed")
    if "clinvar_conflicting" in groups:
        buckets.append("clinvar_conflicting")
    if "clinvar_vus" in groups:
        buckets.append("clinvar_vus")
    if "clinvar_drug_response" in groups:
        buckets.append("drug_response")
    if "clinvar_risk_association_protective" in groups:
        buckets.append("risk_factor_or_association")
    return buckets


def _candidate_buckets(candidate: dict[str, Any]) -> list[str]:
    tags = set(candidate["tags"])
    buckets = [
        bucket for record in candidate["clinvar"]["records"]
        for bucket in _record_buckets(record, candidate)
    ]
    if "needs_public_population_evidence" in tags:
        buckets.append("needs_population_evidence")
    if "population_frequency_common" in tags:
        buckets.append("population_common_context")
    if "population_frequency_rare" in tags:
        buckets.append("population_rare_context")
    if _candidate_quality_context_needed(candidate):
        buckets.append("quality_or_low_call_support_context")
    return _ordered_bucket_names(buckets)


def _ordered_bucket_counts(bucket_counts: Counter[str]) -> list[list[Any]]:
    ordered = [[bucket, bucket_counts[bucket]] for bucket in _bucket_order() if bucket_counts[bucket]]
    extra = sorted(bucket for bucket in bucket_counts if bucket not in CLINVAR_CANDIDATE_BUCKET_DESCRIPTIONS)
    ordered.extend([[bucket, bucket_counts[bucket]] for bucket in extra])
    return ordered


def _ordered_candidate_evidence_group_counts(group_counts: Counter[str]) -> list[list[Any]]:
    ordered = [
        [group, group_counts[group]]
        for group, _description in CANDIDATE_EVIDENCE_GROUPS
        if group_counts[group]
    ]
    extra = sorted(group for group in group_counts if group not in CANDIDATE_EVIDENCE_GROUP_DESCRIPTIONS)
    ordered.extend([[group, group_counts[group]] for group in extra])
    return ordered


def _available_evidence_group_summary(group_counts: Counter[str]) -> list[dict[str, Any]]:
    summary: list[dict[str, Any]] = []
    for group, description in CANDIDATE_EVIDENCE_GROUPS:
        count = group_counts[group]
        if not count:
            continue
        summary.append(
            {
                "group": group,
                "count": count,
                "description": description,
                "how_to_select": {
                    "operation": "clinvar.scan_candidates",
                    "params": {"evidence_groups": [group]},
                },
            }
        )
    return summary


def _candidate_bucket_summary(
    candidates: list[dict[str, Any]],
    emitted_candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    emitted_keys = {_candidate_identity(candidate): index for index, candidate in enumerate(emitted_candidates)}
    summary: list[dict[str, Any]] = []
    for bucket, description in CLINVAR_CANDIDATE_BUCKETS:
        bucket_candidates = [candidate for candidate in candidates if bucket in candidate["buckets"]]
        if not bucket_candidates:
            continue
        emitted_indices = [
            emitted_keys[_candidate_identity(candidate)]
            for candidate in bucket_candidates
            if _candidate_identity(candidate) in emitted_keys
        ]
        summary.append(
            {
                "bucket": bucket,
                "description": description,
                "count": len(bucket_candidates),
                "emitted_candidate_indices": emitted_indices[:20],
                "example_variants": [
                    _candidate_bucket_example(candidate, bucket) for candidate in bucket_candidates[:5]
                ],
            }
        )
    return summary


def _candidate_bucket_example(candidate: dict[str, Any], bucket: str) -> dict[str, Any]:
    variant = _candidate_query_allele(candidate)
    records = candidate["clinvar"]["records"]
    # Population and call quality belong to the allele as a whole.
    scoped = [record for record in records if bucket in _record_buckets(record, candidate)] or records
    return {
        "variant": {
            "chrom": variant.get("chrom"),
            "pos": variant.get("pos"),
            "ref": variant.get("ref"),
            "alt": variant.get("alt"),
            "id": candidate["variant"].get("id"),
            "genotype": candidate["variant"].get("genotype"),
        },
        "genes": sorted({gene for record in scoped for gene in record["genes"]}),
        "clinvar_ids": _ordered_unique(record["clinvar_id"] for record in scoped if record["clinvar_id"]),
        "clinvar_triage_score": _clinvar_triage_score(scoped),
        "tags": _with_population_tags(_candidate_tags(scoped), candidate["population_evidence"]),
    }


def _candidate_identity(candidate: dict[str, Any]) -> tuple[str, int, str, str]:
    variant = _candidate_query_allele(candidate)
    return (
        str(variant.get("chrom")),
        int(variant.get("pos") or 0),
        str(variant.get("ref")),
        str(variant.get("alt")),
    )


def _candidate_query_allele(candidate: dict[str, Any]) -> dict[str, Any]:
    allele = candidate.get("candidate_allele")
    if isinstance(allele, dict):
        return allele
    return candidate["variant"]


def _ordered_bucket_names(buckets: list[str]) -> list[str]:
    order = {bucket: index for index, bucket in enumerate(_bucket_order())}
    return sorted(set(buckets), key=lambda bucket: (order.get(bucket, len(order)), bucket))


def _bucket_order() -> list[str]:
    return [bucket for bucket, _description in CLINVAR_CANDIDATE_BUCKETS]


def _is_homozygous_alternate_genotype(genotype: Any) -> bool:
    if genotype is None:
        return False
    called = called_genotype_tokens(genotype)
    return len(called) >= 2 and len(set(called)) == 1 and called[0] != "0"


def _is_heterozygous_genotype(genotype: Any) -> bool:
    if genotype is None:
        return False
    called = called_genotype_tokens(genotype)
    return len(called) >= 2 and len(set(called)) > 1


def _sample_quality_context_needed(variant: dict[str, Any]) -> bool:
    if any(variant.get(field) not in (None, "", "PASS") for field in ("filter", "genotype_filter")):
        return True
    depth = _optional_int_value(variant.get("depth"))
    genotype_quality = _optional_int_value(variant.get("genotype_quality"))
    return (depth is not None and depth < DEPTH.value()) or (genotype_quality is not None and genotype_quality < GQ.value())


def _candidate_quality_context_needed(candidate: dict[str, Any]) -> bool:
    support = candidate.get("genotype_support") if isinstance(candidate.get("genotype_support"), dict) else {}
    support_status = support.get("support_status")
    if support_status and support_status != "supported":
        return True
    return _sample_quality_context_needed(candidate["variant"])


def _candidate_decision_points(
    tags: list[str],
    population_evidence: dict[str, Any],
    genotype_support: dict[str, Any],
    *,
    match_provenance: dict[str, Any],
) -> list[str]:
    decisions = [
        "Decide whether this candidate is worth gathering variant evidence for, based on the user's question and candidate bucket context.",
        f"Use genotype_support status {genotype_support['support_status']} before interpreting this row; weak/unknown/no-call support should be downgraded or blocked.",
        "After gathering evidence, interpret ClinVar significance together with review status, zygosity, inheritance context, and population frequency.",
    ]
    if {"clinvar_strict_p_lp", "clinvar_low_penetrance"}.intersection(tags) and population_evidence["status"] != "present":
        decisions.append("Because ClinVar has P/LP evidence, the agent should usually gather variant evidence with missing gnomAD population fetch enabled before explaining importance.")
    if population_evidence["status"] == "present":
        decisions.append("Use population evidence according to the user's question; check source dates if currentness matters.")
    if "population_frequency_context_needed" in tags:
        decisions.append("Use population frequency according to the user's intent; common variants can still matter for risk, pharmacogenomics, carrier, or trait questions, while rare-disease interpretation needs inheritance, penetrance, phenotype, and source context.")
    if "population_frequency_rare" in tags:
        decisions.append("Population evidence is rare in public data, but rarity alone does not establish pathogenicity.")
    if "clinvar_vus" in tags:
        decisions.append("Treat VUS as uncertain and decide whether more evidence is worth collecting.")
    if "clinvar_conflicting" in tags:
        decisions.append("Keep conflicting ClinVar assertions visible and inspect the gathered variant evidence.")
    match_bases = {
        str(basis)
        for basis, _count in (match_provenance.get("match_basis_counts") or [])
    }
    if MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE in match_bases:
        decisions.append(
            "Treat consumer-array ClinVar hits as allele inference from array genotype strings, "
            "not exact VCF allele observations; confirm the source evidence before clinical use."
        )
    decisions.append("Use family, segregation, and phased sample data for de novo status, segregation, or cis/trans phase.")
    return decisions


def _candidate_private_genotype_support(
    latest: dict[str, Any] | None, *, checked: bool,
) -> dict[str, Any]:
    if not checked:
        return _candidate_unclassified_genotype_support("No private evidence DB was available for genotype-support classification.")
    if not latest:
        return _candidate_unclassified_genotype_support("No private genotype_support row exists for this allele.")
    status = str(latest.get("support_status") or "unknown")
    observation = latest.get("sample_observation") if isinstance(latest.get("sample_observation"), dict) else {}
    return {
        "source": "private_db",
        "support_status": status,
        "evidence_class": latest.get("evidence_class") or _genotype_support_evidence_class(status),
        "reason": observation.get("limitation") or "stored genotype-support result",
        "stage_2_rule": (
            "may be used as sample_observation evidence"
            if status == "supported"
            else "use as limited sample context until stronger sample evidence supports the personal finding"
        ),
        "accepted_report_evidence_classes": latest.get("accepted_report_evidence_classes") or [],
        "stored_support": {
            "status": "available",
            "created_at": latest.get("created_at"),
            "genotype": observation.get("genotype"),
            "zygosity": observation.get("zygosity"),
            "depth": observation.get("depth"),
            "genotype_quality": observation.get("genotype_quality"),
            "filter": observation.get("filter"),
            "evidence_boundaries": latest.get("evidence_boundaries"),
        },
    }


def _candidate_unclassified_genotype_support(reason: str) -> dict[str, Any]:
    return {
        "source": "active_genome_index_reader_not_classified",
        "support_status": "not_checked",
        "evidence_class": "genotype_support_unknown",
        "reason": reason,
        "accepted_report_evidence_classes": [],
        "stored_support": {"status": "missing"},
    }


def _genotype_support_evidence_class(status: str) -> str:
    return {
        "supported": "genotype_support_supported",
        "weak": "genotype_support_weak",
        "unknown": "genotype_support_unknown",
        "no_call": "genotype_support_no_call",
        "not_observed": "genotype_support_not_observed",
    }.get(status, "genotype_support_unknown")


def _emitted_candidates(
    candidates: list[dict[str, Any]],
    *,
    selected_evidence_groups: list[str],
    limit: int,
) -> list[dict[str, Any]]:
    """Cap a sorted inventory without letting one evidence group crowd out another.

    Half of ``limit`` is reserved in equal shares for the strongest candidates
    of each selected group; the rest is filled in overall sort order. A whole
    genome carries far more conflicting and uncertain rows than ``limit``, so
    an unreserved cut would emit no risk-factor or drug-response rows at all.
    """

    if len(candidates) <= limit:
        return list(candidates)
    reserved_per_group = limit // (2 * len(selected_evidence_groups))
    chosen: set[int] = set()
    for group in selected_evidence_groups:
        members = [index for index, candidate in enumerate(candidates) if group in candidate["evidence_groups"]]
        chosen.update(members[:reserved_per_group])
    for index in range(len(candidates)):
        if len(chosen) >= limit:
            break
        chosen.add(index)
    return [candidates[index] for index in sorted(chosen)]


def _candidates_by_evidence_group(
    candidates: list[dict[str, Any]],
    emitted_candidates: list[dict[str, Any]],
    *,
    selected_evidence_groups: list[str],
) -> list[dict[str, Any]]:
    """One compact row per emitted candidate, listed under each selected group.

    ``selected`` counts every candidate in the group and ``emitted`` the rows
    listed here, so a partly emitted group is visible as such.
    """

    selected: Counter[str] = Counter()
    for candidate in candidates:
        selected.update(candidate["evidence_groups"])
    by_group: list[dict[str, Any]] = []
    for group in selected_evidence_groups:
        if not selected[group]:
            continue
        rows = [
            _candidate_group_row(candidate, group)
            for candidate in emitted_candidates
            if group in candidate["evidence_groups"]
        ]
        by_group.append({"group": group, "selected": selected[group], "emitted": len(rows), "candidates": rows})
    return by_group


def _candidate_group_row(candidate: dict[str, Any], group: str) -> dict[str, Any]:
    variant = _candidate_query_allele(candidate)
    genotype = candidate["variant"].get("genotype")
    records = candidate["clinvar"]["records"]
    selected = [record for record in records if group in record["evidence_groups"]]
    provenance = candidate["match_provenance"]
    bases = {name for record in selected for name, _ in record["match_basis_counts"]}
    primary = provenance["primary_match_basis"]
    row = {
        "variant": "{chrom}-{pos}-{ref}-{alt}".format(
            chrom=variant.get("chrom"), pos=variant.get("pos"), ref=variant.get("ref"), alt=variant.get("alt")
        ),
        "rsid": None,
        **sample_identifiers(candidate["variant"]),
        "clinvar_ids": _ordered_unique(record["clinvar_id"] for record in selected if record["clinvar_id"]),
        "match_basis": primary if primary in bases else min(bases),
        **{key: candidate["variant"][key] for key in ("observed_alleles", "filter", "depth", "genotype_quality")
           if candidate["variant"].get(key) is not None},
        "genes": sorted({gene for record in selected for gene in record["genes"]}),
        "genotype": genotype,
        "homozygous_alternate": _is_homozygous_alternate_genotype(genotype) if genotype is not None else None,
        "clinical_significance": _ordered_unique(record["clinical_significance"] or "missing" for record in selected),
        "review_status": _ordered_unique(record["review_status"] or "missing" for record in selected),
        "conditions": _ordered_unique(record["conditions"] for record in selected if record["conditions"]),
        "global_allele_frequency": candidate["population_evidence"].get("max_global_allele_frequency"),
        "genotype_support": candidate["genotype_support"].get("support_status"),
    }
    if "filter" in row:
        # A nullable column keeps absent FT distinct from a trailing empty
        # sample value when mixed FORMAT layouts share a compact table.
        row["genotype_filter"] = candidate["variant"]["genotype_filter"]
    if len(records) > 1:
        row["clinvar_records"] = records
    elif records[0]["condition_identifiers"] is not None:
        row["condition_identifiers"] = records[0]["condition_identifiers"]
    if "sample_call_state" in provenance:
        row["sample_call_state"] = provenance["sample_call_state"]
        row["sample_calls"] = provenance["sample_calls"]
        if "locus_issues" in provenance:
            row["locus_issues"] = provenance["locus_issues"]
    return row
