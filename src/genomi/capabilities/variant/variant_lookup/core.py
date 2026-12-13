from __future__ import annotations

from pathlib import Path
from typing import Any

from ....active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ....active_genome_index.coordinate_build import require_agi_build

from .context import (
    _build_variant_envelope,
    _public_context,
    _sample_context,
    _support_context,
    _target_inventory,
    _unanswered_components,
)
from .parsing import (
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
    bound_agi_reader: ActiveGenomeIndexReader | None = None,
    bound_agi_record: JsonObject | None = None,
    bound_agi_selection: str = "explicit_binding",
    clinvar_library_installed: bool = False,
) -> JsonObject:
    """Return deterministic facts for flexible variant-like input.

    This operation is deliberately read-only. It searches parsed Active Genome Index records
    and existing evidence stores; external APIs and evidence writes remain
    separate tools selected by the host agent.
    """

    bounded_limit = max(1, min(int(limit or 20), 200))
    warnings: list[str] = []
    if (bound_agi_reader is None) != (bound_agi_record is None):
        raise ValueError(
            "bound_agi_reader and bound_agi_record must be supplied together"
        )
    if bound_agi_reader is not None and bound_agi_record is not None:
        runs = [(bound_agi_record, bound_agi_selection)]
    else:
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
    sample_context, opened_agi_readers = _sample_context(
        all_targets,
        runs=runs,
        include_fail=include_fail,
        limit=bounded_limit,
        warnings=warnings,
        bound_agi_reader=bound_agi_reader,
    )
    support_context = _support_context(
        all_targets,
        runs=runs,
        genome_build=effective_build,
        limit=bounded_limit,
        warnings=warnings,
        bound_agi_reader=bound_agi_reader,
        opened_agi_readers=opened_agi_readers,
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
        clinvar_library_installed=clinvar_library_installed and not public_context.get("clinvar_release_gap"),
    )
    if public_context.get("clinvar_release_gap"):
        variant_env.setdefault("guidance", []).append("stale_clinvar_release:refresh_matches_before_classification")
        if runs:
            variant_env.setdefault("next_actions", []).append(
                {"action": "refresh_genome_matches", "operation": "clinvar.match_variants"}
            )
    return {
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
