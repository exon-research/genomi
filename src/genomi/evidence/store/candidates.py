from __future__ import annotations

from contextlib import nullcontext
from collections import Counter
from pathlib import Path
from typing import Any
from ...runtime.parameters.evidence import COMMON_AF, RARE_AF
from ...runtime.parameters.observations import DEPTH, GQ
from ...runtime.handoff import evidence_context
from .. import envelope as _env
from ..candidate_evidence import (
    DIRECT_SOURCE_MATCH,
    NEGATIVE_OR_CONFLICTING_EVIDENCE,
    answerability_for_lane,
    apply_evidence_view,
    evidence_support_level_for_score,
    empty_lanes,
    evidence_view,
    lane,
)
from ..task_profiles import CLINVAR_CANDIDATE_SCAN

from .constants import (
    CANDIDATE_EVIDENCE_GROUPS,
    CANDIDATE_RULE_SET_VERSION,
)
from .candidate_cache import CandidateCache
from .clinvar_files import match_checksum, match_manifest, output_lock, require_separate_output
from .clinvar_match import match_filter_coverage
from .candidate_catalog import CandidateCatalog, select_matches
from .allele_evidence import Allele, AlleleEvidence, read_allele_evidence
from .candidate_scoring import (
    _available_evidence_group_summary,
    _build_candidate,
    _candidate_bucket_summary,
    _candidate_buckets,
    _candidate_inventory_sort_key,
    _emitted_candidates,
    _candidates_by_evidence_group,
    _normalize_candidate_evidence_groups,
    _ordered_bucket_counts,
    _ordered_candidate_evidence_group_counts,
)
from .candidate_groups import build_candidate_review_groups, candidate_id
from .clinvar_match_provenance import (
    MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE,
    MATCH_BASIS_LIFTOVER_EXACT_ALLELE,
    MATCH_BASIS_LIFTOVER_MULTIALLELIC_ALT,
    MATCH_BASIS_MULTIALLELIC_ALT,
)



def extract_clinvar_candidates(
    matches_path: str | Path,
    evidence_db: str | Path | None = None,
    output_path: str | Path | None = None,
    *,
    genome_build: str = "GRCh38",
    population_source: str | None = None,
    population: str | None = None,
    limit: int = 200,
    evidence_groups: list[str] | None = None,
    expected_agi_snapshot_id: str | None = None,
    complete_group_rows: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    matches_path = Path(matches_path)
    if not matches_path.exists():
        raise FileNotFoundError(matches_path)
    evidence_db_path = Path(evidence_db) if evidence_db is not None else None
    if evidence_db_path is not None and not evidence_db_path.exists():
        raise FileNotFoundError(evidence_db_path)
    if limit < 1:
        raise ValueError("limit must be >= 1")
    selected_evidence_groups = _normalize_candidate_evidence_groups(evidence_groups)
    selection = {
        "genome_build": genome_build,
        "population_source": population_source,
        "population": population,
        "limit": limit,
        "selected_evidence_groups": selected_evidence_groups,
        "default_groups_applied": evidence_groups is None,
    }
    output = Path(output_path) if output_path is not None else None
    provenance = match_manifest(matches_path)
    if output is not None:
        # An AGI build can leave a persistent advisory lock beside the
        # database. Reject overlapping destinations before taking any lock.
        inputs = [matches_path, Path(f"{matches_path}.genomi-manifest.json"), evidence_db_path]
        for key in ("input_active_genome_index", "input_vcf"):
            sample = provenance.get(key)
            if isinstance(sample, dict) and sample.get("path"):
                inputs.append(Path(sample["path"]))
        require_separate_output(output, *inputs, release=provenance.get("clinvar_evidence"))
        output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with output_lock(output) if output is not None else nullcontext():
        sample_input_id = provenance.get("sample_input_id")
        if expected_agi_snapshot_id and sample_input_id != expected_agi_snapshot_id:
            raise ValueError("ClinVar matches do not belong to the selected Active Genome Index snapshot.")
        selection["thresholds"] = {p.name: p.value() for p in (COMMON_AF, RARE_AF, DEPTH, GQ)}
        # A page needs every compact group row in stable order, independent of
        # the detailed inventory's limit. Cache one private projection across
        # pages, including the first call that omitted the default groups.
        cache_selection = selection
        if complete_group_rows:
            cache_selection = {**selection, "complete_group_rows": True}
            del cache_selection["default_groups_applied"]
        cache = CandidateCache(matches_path, provenance, evidence_db_path, output, cache_selection) if output else None

        def evidence_for(alleles: list[Allele]) -> AlleleEvidence | None:
            if evidence_db_path is None:
                return None
            return read_allele_evidence(
                evidence_db_path, alleles, genome_build=genome_build, population_source=population_source,
                population=population, sample_input_id=sample_input_id, output=output,
            )

        def result(payload: dict[str, Any], evidence_sha256: str | None) -> dict[str, Any]:
            if complete_group_rows:
                payload["selection"]["default_groups_applied"] = evidence_groups is None
                payload["_inventory_source"] = {
                    "matches": provenance["output_sha256"] if sample_input_id else match_checksum(matches_path, None),
                    "evidence": evidence_sha256,
                    "release": provenance.get("clinvar_evidence"),
                }
            return payload

        projection = cache.lookup() if cache and not force else None
        evidence = None
        if projection is not None:
            evidence = evidence_for(projection.alleles)
            if (evidence.digest() if evidence else None) == projection.evidence_sha256:
                return result(cache.restore(projection), projection.evidence_sha256)

        catalog = select_matches(matches_path, selected_evidence_groups)
        alleles = list(catalog.selected)
        if projection is None or projection.alleles != alleles:
            evidence = evidence_for(alleles)
        payload = _build_inventory(
            matches_path, output, selection, catalog, evidence, complete_group_rows=complete_group_rows,
            pass_only=provenance.get("pass_only"),
        )
        evidence_sha256 = evidence.digest() if evidence and (cache or complete_group_rows) else None
        if cache:
            cache.store(payload, alleles, evidence_sha256)
        return result(payload, evidence_sha256)


def _build_inventory(
    matches_path: Path,
    output: Path | None,
    selection: dict[str, Any],
    catalog: CandidateCatalog,
    evidence: AlleleEvidence | None,
    *,
    complete_group_rows: bool,
    pass_only: bool | None,
) -> dict[str, Any]:
    genome_build = selection["genome_build"]
    population_source = selection["population_source"]
    population = selection["population"]
    limit = selection["limit"]
    selected_evidence_groups = selection["selected_evidence_groups"]
    candidates = []
    for index, (key, group) in enumerate(catalog.selected.items()):
        candidate = _build_candidate(
            group,
            population_query=evidence.population_query(index, key) if evidence else None,
            latest_support=evidence.support.get(index) if evidence and not catalog.multiple_samples else None,
        )
        candidate["buckets"] = _candidate_buckets(candidate)
        candidates.append(candidate)
    catalog.selected.clear()
    candidates.sort(key=_candidate_inventory_sort_key)
    emitted_candidates = _emitted_candidates(
        candidates,
        selected_evidence_groups=selected_evidence_groups,
        limit=limit,
    )
    tag_counts: Counter[str] = Counter()
    bucket_counts: Counter[str] = Counter()
    available_evidence_group_counts = catalog.available
    for candidate in candidates:
        tag_counts.update(candidate["tags"])
        bucket_counts.update(candidate["buckets"])
    candidate_evidence = _clinvar_candidate_evidence_view(
        emitted_candidates,
        genome_build=genome_build,
        multiple_samples=catalog.multiple_samples,
        selected_evidence_groups=selected_evidence_groups,
        population_source=population_source,
        population=population,
    )
    # The source groups describe alleles. Clinical review groups would imply
    # those observations co-occurred in one person.
    candidate_review_groups = build_candidate_review_groups([] if catalog.multiple_samples else candidates)

    payload = {
        "status": "completed",
        "input": str(matches_path),
        "output": str(output) if output is not None else None,
        "rule_set_version": CANDIDATE_RULE_SET_VERSION,
        "action": {
            "name": "build-candidate-inventory",
            "purpose": "Build source-derived candidate inventory from provenance-marked ClinVar matches so the agent can inspect evidence lenses and decide what facts are missing for the user's question.",
            "result_type": "deterministic candidate inventory with selected candidates, all available ClinVar evidence lenses, bucket summaries, and evidence-context guidance",
            "scope": [
                "builds source-derived candidate evidence lenses",
                "keeps user-intent selection with the host agent",
                "feeds clinical interpretation and current source review performed by later tools",
            ],
        },
        "selection": {
            **selection,
            "not_selected_evidence_groups": [
                group
                for group, _description in CANDIDATE_EVIDENCE_GROUPS
                if group not in set(selected_evidence_groups)
                and available_evidence_group_counts[group]
            ],
        },
        "available_evidence_groups": _available_evidence_group_summary(available_evidence_group_counts),
        "summary": {
            "total_match_records": sum(catalog.provenance.values()),
            "total_match_variants": catalog.variants,
            "total_exact_match_variants": catalog.exact,
            "total_exact_allele_match_variants": catalog.exact,
            "total_consumer_array_inferred_match_variants": catalog.inferred,
            "selected_candidate_variants": len(candidates),
            "emitted_candidate_variants": len(emitted_candidates),
            "truncated": len(candidates) > limit,
            "match_basis_counts": catalog.provenance.most_common(),
            "available_evidence_group_counts": _ordered_candidate_evidence_group_counts(
                available_evidence_group_counts
            ),
            "tag_counts": tag_counts.most_common(),
            "bucket_counts": _ordered_bucket_counts(bucket_counts),
            "clinical_significance_counts": catalog.significance.most_common(),
            "review_status_counts": catalog.review.most_common(),
        },
        "candidate_buckets": _candidate_bucket_summary(candidates, emitted_candidates),
        "evidence_options": _candidate_inventory_options(
            selected_evidence_groups,
            available_evidence_group_counts,
            emitted_candidates,
        ),
        "evidence_context": evidence_context(
            "research",
            reason="Candidate inventory is static evidence; the agent chooses the target and continues in intent research when source context is needed.",
        ),
        "notes": [
            "This command builds a deterministic candidate inventory for host-agent clinical-context interpretation.",
            "User questions are open-ended and belong to the agent's reasoning; evidence lenses are source-derived filters, not intent presets.",
            "candidate_buckets are evidence summary groups, not diagnoses.",
            "clinvar_triage_score is only a ClinVar evidence-strength display aid, not a clinical priority score.",
            "Use match_basis_counts and each candidate's match_provenance before treating a ClinVar hit as an exact VCF allele observation.",
            "summary.total_exact_match_variants counts exact allele provenance only; use summary.total_match_variants for all provenance-marked matches.",
            "Population frequency tags are facts for the agent to interpret against user intent; clinvar_triage_score remains a ClinVar evidence-strength display aid.",
            "Missing population evidence means run a population evidence tool if the candidate is worth investigating.",
        ],
        "candidates_by_evidence_group": _candidates_by_evidence_group(
            candidates,
            candidates if complete_group_rows else emitted_candidates,
            selected_evidence_groups=selected_evidence_groups,
        ),
        "candidate_inventory": emitted_candidates,
        "candidate_review_groups": candidate_review_groups,
    }
    apply_evidence_view(
        payload,
        candidate_evidence,
        operation="clinvar.scan_candidates",
        personal_context=_env._personal_context(uses_personal_dna=True, source="clinvar_matches"),
        coverage=match_filter_coverage(pass_only) if pass_only is not None else None,
    )
    return payload


def _clinvar_candidate_evidence_view(
    candidates: list[dict[str, Any]],
    *,
    genome_build: str,
    multiple_samples: bool,
    selected_evidence_groups: list[str],
    population_source: str | None,
    population: str | None,
) -> dict[str, Any]:
    matrix = [_clinvar_candidate_matrix_row(candidate, rank=index + 1) for index, candidate in enumerate(candidates)]
    decision_policy = {
        "policy_id": "clinvar_candidate_scan_v1",
        "ranking_order": [
            "ClinVar evidence group selected for review",
            "ClinVar triage evidence strength",
            "variant coordinate for deterministic tie-breaking",
        ],
        "rule": (
            "Provenance-marked ClinVar/sample matches create direct candidate evidence lanes for review. "
            "The lane ranks review targets; it is not a diagnosis or clinical-priority score."
        ),
    }
    warnings = []
    if not matrix:
        warnings.append("no_clinvar_candidate_matches:selected_evidence_groups_empty")
    return evidence_view(
        task_profile=CLINVAR_CANDIDATE_SCAN,
        query={
            "genome_build": genome_build,
            **({"sample_call_state": "multiple_samples"} if multiple_samples else {}),
            "selected_evidence_groups": selected_evidence_groups,
            "population_source": population_source,
            "population": population,
        },
        candidate_matrix=matrix,
        infer_top_observed_candidate=not multiple_samples,
        evidence_policy=decision_policy,
        warnings=warnings,
    )


def _clinvar_candidate_matrix_row(candidate: dict[str, Any], *, rank: int) -> dict[str, Any]:
    clinvar = candidate.get("clinvar") or {}
    score = min(1.0, max(0.0, float(candidate.get("clinvar_triage_score") or 0) / 120.0))
    best_lane = DIRECT_SOURCE_MATCH if clinvar.get("clinvar_ids") else NEGATIVE_OR_CONFLICTING_EVIDENCE
    lanes = empty_lanes()
    lanes[best_lane] = lane(
        best_lane,
        status="present",
        score=score,
        source="ClinVar",
        matched_text=_clinvar_candidate_matched_text(candidate),
        source_id=", ".join(str(item) for item in (clinvar.get("clinvar_ids") or [])[:5]) or None,
        note=_clinvar_match_lane_note(candidate),
    )
    return {
        "candidate_id": candidate_id(candidate),
        "candidate_type": "variant",
        "rank": rank,
        "score": score,
        "evidence_support_level": evidence_support_level_for_score(score),
        "answerability": answerability_for_lane(best_lane),
        "best_evidence_lane": best_lane,
        "evidence_lanes": lanes,
        "supporting_evidence": [
            {
                "source": "ClinVar",
                "clinvar_ids": clinvar.get("clinvar_ids") or [],
                "clinvar_records": clinvar.get("records") or [],
                "clinical_significance_counts": clinvar.get("clinical_significance_counts") or [],
                "review_status_counts": clinvar.get("review_status_counts") or [],
                "conditions": clinvar.get("conditions") or [],
                "genes": candidate.get("genes") or [],
                "population_evidence": candidate.get("population_evidence") or {},
                "genotype_support": candidate.get("genotype_support") or {},
                "match_provenance": candidate.get("match_provenance") or {},
                "match_basis_counts": clinvar.get("match_basis_counts") or [],
                "source_format_counts": clinvar.get("source_format_counts") or [],
                "source_record_format_counts": clinvar.get("source_record_format_counts") or [],
                "agi_record_format_counts": clinvar.get("agi_record_format_counts") or [],
            }
        ],
        "counter_evidence": _clinvar_counter_evidence(candidate),
        "why_not_selected": [] if rank == 1 else ["Lower deterministic ClinVar candidate triage rank than the selected review target."],
    }


def _clinvar_match_lane_note(candidate: dict[str, Any]) -> str:
    match_bases = {
        str(basis)
        for basis, _count in ((candidate.get("match_provenance") or {}).get("match_basis_counts") or [])
    }
    if MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE in match_bases:
        return "candidate includes consumer-array allele inference from an observed genotype string; do not describe it as an exact VCF allele match"
    if MATCH_BASIS_LIFTOVER_EXACT_ALLELE in match_bases:
        return "candidate is an exact sample allele match after liftover to the ClinVar cache build"
    if MATCH_BASIS_LIFTOVER_MULTIALLELIC_ALT in match_bases:
        return "candidate is a selected alternate allele from a multiallelic sample record after liftover"
    if MATCH_BASIS_MULTIALLELIC_ALT in match_bases:
        return "candidate is a selected alternate allele from a multiallelic sample record"
    return "candidate is an exact sample allele match to ClinVar records"


def _clinvar_candidate_matched_text(candidate: dict[str, Any]) -> str:
    clinvar = candidate.get("clinvar") or {}
    significance = ", ".join(f"{label}:{count}" for label, count in (clinvar.get("clinical_significance_counts") or [])[:3])
    genes = ", ".join(candidate.get("genes") or [])
    return f"{candidate_id(candidate)} {genes} {significance}".strip()


def _clinvar_counter_evidence(candidate: dict[str, Any]) -> list[dict[str, Any]]:
    counter: list[dict[str, Any]] = []
    tags = set(candidate.get("tags") or [])
    if "clinvar_conflicting" in tags or "review_status_conflicting" in tags:
        counter.append({"type": "conflicting_classification", "note": "ClinVar records include conflicting classification context."})
    if "population_frequency_common" in tags or "population_homozygotes_present" in tags:
        counter.append({"type": "population_tension", "note": "Public population evidence may downgrade disease-style interpretation."})
    if "clinvar_benign_or_likely_benign" in tags:
        counter.append({"type": "benign_classification", "note": "ClinVar includes benign or likely benign classification context."})
    return counter


def _candidate_inventory_options(
    selected_evidence_groups: list[str],
    available_evidence_group_counts: Counter[str],
    emitted_candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    evidence_options: list[dict[str, Any]] = []
    not_selected = [
        group
        for group, _description in CANDIDATE_EVIDENCE_GROUPS
        if group not in set(selected_evidence_groups) and available_evidence_group_counts[group]
    ]
    if not_selected:
        evidence_options.append(
            {
                "component": "candidate_inventory_lens",
                "state": "additional_source_groups_available",
                "available_operation": "clinvar.scan_candidates",
                "available_values": not_selected,
                "evidence_context": evidence_context(
                    "static",
                    reason="Rebuilding a source-derived candidate inventory is deterministic static annotation work.",
                ),
            }
        )
    if emitted_candidates:
        first = emitted_candidates[0]["candidate_allele"]
        options = ["--fetch-missing-gnomad"]
        if emitted_candidates[0].get("population_evidence", {}).get("status") == "present":
            options = []
        evidence_options.append(
            {
                "component": "selected_candidate_evidence",
                "state": "available_for_target_scoped_lookup",
                "available_operation": "variant.gather_allele_context",
                "target": {"chrom": first.get("chrom"), "pos": first.get("pos"), "ref": first.get("ref"), "alt": first.get("alt")},
                "options": options,
                "evidence_context": evidence_context(
                    "research",
                    reason="Selected candidate alleles move from static inventory into target-scoped research gathering.",
                ),
            }
        )
    if emitted_candidates:
        evidence_options.append(
            {
                "component": "selected_candidate_reviewed_source_context",
                "state": "may_be_needed_for_interpretation",
                "available_operations": ["research.record", "variant.gather_allele_context", "variant.gather_gene_context"],
                "evidence_context": evidence_context(
                    "research",
                    reason="Focused Journal source-review findings must be stored before candidate interpretation or reporting.",
                ),
            }
        )
    elif not not_selected:
        evidence_options.append(
            {
                "component": "candidate_inventory",
                "state": "no_candidates_selected",
                "evidence_boundary": "No candidates were selected in the chosen ClinVar match inventory lenses.",
                "evidence_context": evidence_context(
                    "research",
                    reason="No static candidates were selected; any further answer or broader target decision belongs in intent research.",
                ),
            }
        )
    return evidence_options
