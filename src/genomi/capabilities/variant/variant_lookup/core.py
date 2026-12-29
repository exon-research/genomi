from __future__ import annotations

from pathlib import Path
from typing import Any

from ....active_genome_index.coordinate_build import require_agi_build
from ....active_genome_index.overlap_calls import MAX_LOCUS_RECORDS
from ....coordinates import chromosome_key
from ....runtime.context.agi_access import session_read_targets
from ...clinvar.actions import refresh_matches_action

from .context import (
    _build_variant_envelope,
    _public_context,
    _sample_context,
    _support_context,
    _target_inventory,
    _unanswered_components,
)
from .parsing import (
    _allele_target,
    _bounded_limit,
    _clean_allele,
    _clean_chrom,
    _dedupe_targets,
    _effective_genome_build,
    _inferred_allele_targets,
    _int_or_none,
    _normalize_rsid,
    _resolve_targets,
)
from .runs import _selected_evidence_dbs, _selected_runs

JsonObject = dict[str, Any]


def lookup_variant(
    *,
    query: str | None = None,
    rsid: str | None = None,
    chrom: str | None = None,
    pos: int | str | None = None,
    ref: str | None = None,
    alt: str | None = None,
    region: str | None = None,
    genome_build: str = "GRCh38",
    db: str | Path | None = None,
    shared_db: str | Path | None = None,
    agi_id: str | None = None,
    include_active_genome_index: bool = True,
    include_known_active_genome_indexes: bool = False,
    include_fail: bool = False,
    limit: int = 20,
    clinvar_library_installed: bool = False,
    marker_alleles: tuple[str, str] | None = None,
) -> JsonObject:
    """Return deterministic facts for flexible variant-like input.

    This operation is deliberately read-only. It searches parsed Active Genome Index records
    and existing evidence stores; external APIs and evidence writes remain
    separate tools selected by the host agent.
    """

    bounded_limit = _bounded_limit(limit)
    warnings: list[str] = []
    runs = _selected_runs(
        agi_id=agi_id,
        include_active_genome_index=include_active_genome_index,
        include_known_active_genome_indexes=include_known_active_genome_indexes,
        warnings=warnings,
    )
    if runs and str(genome_build or "").lower() in {"", "auto"}:
        genome_build = runs[0][0].get("genome_build") or "GRCh38"
    effective_build = _effective_genome_build(genome_build)
    for run, _selection in runs:
        require_agi_build(effective_build, run.get("genome_build"))
    targets = _resolve_targets(
        query=query,
        rsid=rsid,
        chrom=chrom,
        pos=pos,
        ref=ref,
        alt=alt,
        region=region,
        genome_build=effective_build,
        warnings=warnings,
    )
    evidence_dbs = _selected_evidence_dbs(
        db=db,
        shared_db=shared_db,
        runs=[run for run, _selection in runs],
    )

    public_context = _public_context(targets, evidence_dbs=evidence_dbs, genome_build=effective_build, limit=bounded_limit, warnings=warnings)
    inferred_targets = _inferred_allele_targets(public_context, genome_build=effective_build)
    all_targets = _dedupe_targets([*targets, *inferred_targets])
    # Named targets authorize direct record matches only. Inferred coordinates,
    # genotype support and cached predictions can include other calls at the site.
    allow_locus_reads = bool(runs) and not session_read_targets()
    locus_runs = runs if allow_locus_reads else []
    sample_context, opened_agi_readers = _sample_context(
        all_targets if allow_locus_reads else targets,
        runs=runs,
        allow_locus_reads=allow_locus_reads,
        include_fail=include_fail,
        limit=MAX_LOCUS_RECORDS + 1 if marker_alleles else bounded_limit,
        warnings=warnings,
    )
    if marker_alleles and allow_locus_reads:
        anchors = {(chromosome_key(row["chrom"]), row["pos"]) for row in sample_context["matches"]}
        if len(anchors) == 1:
            chrom, pos = anchors.pop()
            marker = _allele_target(chrom, pos, *marker_alleles, effective_build, source="marker_definition")
            all_targets = _dedupe_targets([marker, *all_targets])
    support_context = _support_context(
        all_targets,
        runs=locus_runs,
        genome_build=effective_build,
        limit=bounded_limit,
        warnings=warnings,
        opened_agi_readers=opened_agi_readers,
        include_phase=bool(marker_alleles),
    )
    target_inventory = _target_inventory(
        targets=all_targets,
        sample_context=sample_context,
        public_context=public_context,
        support_context=support_context,
    )
    unanswered_components = _unanswered_components(
        targets=all_targets,
        sample_context=sample_context,
        public_context=public_context,
        support_context=support_context,
    )

    query_scope = {
        "text": query,
        "rsid": _normalize_rsid(rsid) if rsid else None,
        "chrom": _clean_chrom(chrom) if chrom else None,
        "pos": _int_or_none(pos),
        "ref": _clean_allele(ref) if ref else None,
        "alt": _clean_allele(alt) if alt else None,
        "region": region,
        "genome_build": effective_build,
        "agi_id": agi_id,
        "include_active_genome_index": include_active_genome_index,
        "include_known_active_genome_indexes": include_known_active_genome_indexes,
        "include_fail": include_fail,
        "limit": bounded_limit,
    }
    variant_env = _build_variant_envelope(
        targets=all_targets,
        sample_context=sample_context,
        public_context=public_context,
        support_context=support_context,
        unanswered_components=unanswered_components,
        query_scope=query_scope,
        clinvar_library_installed=clinvar_library_installed and bool(public_context.get("clinvar_verified_release")),
    )
    if public_context.get("clinvar_release_gap"):
        variant_env.setdefault("guidance", []).append("stale_clinvar_release:refresh_matches_before_classification")
        # The public evidence may be shared across several profiles. There
        # is a unique personal refresh target only for a single genome read.
        if len(runs) == 1 and opened_agi_readers and not session_read_targets():
            run = runs[0][0]
            custom_db = db and (
                not run.get("evidence_db") or Path(db).expanduser().resolve() != Path(run["evidence_db"]).resolve()
            )
            variant_env.setdefault("next_actions", []).append(
                refresh_matches_action(agi_id=run["agi_id"], genome_build=effective_build, requires_db=bool(custom_db))
            )
    personal_predictions = _personal_prediction_context(
        all_targets=all_targets,
        sample_context=sample_context,
        runs=locus_runs,
        opened_agi_readers=opened_agi_readers,
    )
    if personal_predictions:
        consulted = variant_env.setdefault("coverage", {}).setdefault("consulted_sources", [])
        if "alphagenome_avi" not in consulted:
            consulted.append("alphagenome_avi")
        guidance = variant_env.setdefault("guidance", [])
        for code in (
            "computational_prediction:do_not_report_as_clinical_classification",
            "composite_prediction_model:do_not_double_count_dependent_sources",
        ):
            if code not in guidance:
                guidance.append(code)
    result: JsonObject = {
        "query": query_scope,
        "resolved_targets": all_targets,
        "sample_context": sample_context,
        "public_context": public_context,
        "support_context": support_context,
        "target_inventory": target_inventory,
        "unanswered_answer_components": unanswered_components,
        "warnings": warnings,
        "evidence_envelope": variant_env,
    }
    if personal_predictions:
        result["personal_effect_predictions"] = personal_predictions
    return result


def _personal_prediction_context(
    *,
    all_targets: list[JsonObject],
    sample_context: JsonObject,
    runs: list[tuple[JsonObject, str]],
    opened_agi_readers: dict[str, Any],
) -> list[JsonObject]:
    """Attach sub-millisecond personal AVI predictions for approved runs when already materialized."""
    if not runs:
        return []
    from ..effect_prediction import personal_store

    positions: list[tuple[str, int]] = []
    for target in all_targets:
        if target.get("chrom") and target.get("pos"):
            positions.append((str(target["chrom"]), int(target["pos"])))
    for record in sample_context.get("matches") or []:
        if isinstance(record, dict) and record.get("chrom") and record.get("pos"):
            positions.append((str(record["chrom"]), int(record["pos"])))
    if not positions:
        return []

    found: list[JsonObject] = []
    for run, _selection in runs:
        work_dir = run.get("work_dir")
        if not work_dir:
            continue
        agi_id = str(run.get("agi_id") or "")
        reader = opened_agi_readers.get(agi_id)
        origin_id = reader.agi_origin_snapshot_id() if reader is not None else run.get("agi_origin_snapshot_id")
        hit = personal_store.lookup_position_predictions(
            work_dir,
            positions,
            agi_snapshot_id=run.get("agi_snapshot_id"),
            agi_origin_snapshot_id=origin_id,
        )
        if hit is not None:
            found.append({"agi_id": agi_id, **hit})
    return found
