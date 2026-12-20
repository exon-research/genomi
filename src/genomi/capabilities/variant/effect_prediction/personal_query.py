"""Offline, tunable queries over a genome's materialized personal prediction store.

Never re-scans the raw public prediction file and makes zero network requests.
Remains queryable even after the ~88.5 GB public AVI source file is removed.
Composes orthogonal offline evidence axes (AVI score, sequencing quality,
genomic intervals, candidate genes, gnomAD gene constraint, ENCODE cCRE
regulatory elements, local ClinVar matches, and local population frequencies)
while keeping every evidence layer distinct for host-agent synthesis.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable

from ....active_genome_index.reader import ActiveGenomeIndexReader
from ....active_genome_index.snv_observations import canonical_nuclear_chrom
from ....capabilities.analytical_grounding.analytical_grounding.gene_coordinates import (
    resolve_gencode_gene_intervals,
)
from ....capabilities.analytical_grounding.analytical_grounding.library import (
    default_encode_ccre_bed_path,
    default_gencode_gtf_path,
)
from ....capabilities.rare_variants import gene_constraint
from ....capabilities.rare_variants.observed_variants import (
    CONFLICTING,
    CONFLICTING_WITH_PATHOGENIC,
    UNCERTAIN,
    classification as clinvar_classification_class,
    clinvar_reported_frequencies,
)
from ....evidence import envelope as _env
from ....runtime.libraries import manager as library_manager
from ....runtime.parameters.observations import DEPTH, GQ
from . import local_context, personal_store
from .models import (
    ALPHAGENOME_AVI,
    ALPHAGENOME_AVI_LIBRARY,
    avi_model_declaration,
)
from .personal_materialize import (
    COMPOSITE_MODEL_GUIDANCE,
    COMPUTATIONAL_GUIDANCE,
    MATERIALIZE_OPERATION,
    PHRED_RANK_GUIDANCE,
    QUERY_OPERATION,
    SUPPORTED_PERSONAL_MODELS,
)

JsonObject = dict[str, Any]

DEFAULT_MIN_PHRED = 20.0
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_GENES = 20
MAX_GENE_FLANK_BP = 100_000
CLINVAR_FILTERS = ("any", "unclassified_only", "vus_or_conflicting", "matched_only")
SORT_OPTIONS = ("phred", "raw_score", "position")

_ORDER_BY_SQL = {
    "phred": "phred desc, raw_score desc, chrom_code asc, pos asc, allele_code asc",
    "raw_score": "raw_score desc, phred desc, chrom_code asc, pos asc, allele_code asc",
    "position": "chrom_code asc, pos asc, allele_code asc",
}

_REGION_RE = re.compile(r"^(?:chr)?([0-9]+|[XYxy]):(\d+)-(\d+)$")


class InvalidPredictionCursor(ValueError):
    """The continuation cursor does not match this genome, release, or query."""


def query_effect_predictions(
    reader: ActiveGenomeIndexReader,
    *,
    agi_work_dir: str | Path,
    clinvar_matches_path: Path | None = None,
    evidence_db: Path | None = None,
    model: str = ALPHAGENOME_AVI,
    min_phred: float = DEFAULT_MIN_PHRED,
    min_raw_score: float | None = None,
    pass_only: bool = True,
    include_unreported_quality: bool = False,
    chrom: str | None = None,
    region: str | None = None,
    genes: list[str] | None = None,
    gene_flank_bp: int = 0,
    max_gene_loeuf: float | None = None,
    regulatory_only: bool = False,
    clinvar_filter: str = "any",
    max_population_frequency: float | None = None,
    include_local_context: bool = True,
    sort_by: str = "phred",
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> JsonObject:
    """Query materialized personal effect predictions strictly offline."""
    if model not in SUPPORTED_PERSONAL_MODELS:
        return _out_of_scope(
            reason="unsupported_prediction_model",
            query_scope={"model": model},
            observations={"supported_models": list(SUPPORTED_PERSONAL_MODELS)},
        )
    if clinvar_filter not in CLINVAR_FILTERS:
        raise ValueError(f"clinvar_filter must be one of {', '.join(CLINVAR_FILTERS)}")
    if sort_by not in SORT_OPTIONS:
        raise ValueError(f"sort_by must be one of {', '.join(SORT_OPTIONS)}")

    min_depth = DEPTH.value()
    min_gq = GQ.value()
    query_scope: JsonObject = {
        "model": model,
        "min_phred": min_phred,
        **({"min_raw_score": min_raw_score} if min_raw_score is not None else {}),
        "pass_only": pass_only,
        "min_depth": min_depth,
        "min_genotype_quality": min_gq,
        "include_unreported_quality": include_unreported_quality,
        **({"max_gene_loeuf": max_gene_loeuf} if max_gene_loeuf is not None else {}),
        **({"regulatory_only": True} if regulatory_only else {}),
        "clinvar_filter": clinvar_filter,
        **({"max_population_frequency": max_population_frequency} if max_population_frequency is not None else {}),
        "include_local_context": include_local_context,
        "sort_by": sort_by,
        "limit": limit,
    }

    store_file = personal_store.store_path(agi_work_dir, model)
    metadata = personal_store.read_metadata(store_file)

    if metadata is None or metadata.get("materialization_status") != "completed":
        return _not_materialized_response(
            model=model,
            metadata=metadata,
            query_scope=query_scope,
        )

    binding = personal_store.verify_store_binding(
        metadata,
        agi_snapshot_id=reader.verified_snapshot_id,
        agi_origin_snapshot_id=reader.agi_origin_snapshot_id(),
    )
    if binding == "snapshot_mismatch":
        return _snapshot_mismatch_response(
            model=model,
            metadata=metadata,
            current_snapshot=reader.verified_snapshot_id,
            binding=binding,
            query_scope=query_scope,
        )

    genome_build = str(metadata.get("genome_build") or "GRCh38")
    consulted_sources = [f"personal_{model}_store", "active_genome_index"]

    # 1. Coordinate / candidate-gene intervals.
    intervals: list[tuple[int, int, int, str | None, int, int]] | None = None
    gene_resolution: JsonObject | None = None

    if region:
        parsed_region = _parse_region(region)
        query_scope["region"] = region
        intervals = [(personal_store.CHROM_TO_CODE[parsed_region[0]], parsed_region[1], parsed_region[2], None, 0, 0)]
    elif chrom:
        canonical = canonical_nuclear_chrom(chrom)
        if canonical is None:
            return _out_of_scope(
                reason="chromosome_outside_model_scope",
                query_scope={**query_scope, "chrom": chrom},
                observations={"chrom": chrom, "supported_chromosomes": sorted(personal_store.CHROM_TO_CODE)},
            )
        query_scope["chrom"] = canonical
        intervals = [(personal_store.CHROM_TO_CODE[canonical], 1, 10**10, None, 0, 0)]

    if genes:
        gencode_library = f"gencode-{genome_build.lower()}"
        gencode_gtf = _installed_gencode_or_none(genome_build)
        if gencode_gtf is None:
            return _missing_library_response(
                gencode_library,
                intent="resolving candidate gene intervals for personal effect prediction queries",
                query_scope={**query_scope, "genes": list(genes), "gene_flank_bp": gene_flank_bp},
            )
        gene_resolution = resolve_gencode_gene_intervals(gencode_gtf, genes, genome_build=genome_build)
        consulted_sources.append(gencode_library)
        query_scope["genes"] = list(genes)
        query_scope["gene_flank_bp"] = gene_flank_bp
        query_scope["gene_match_basis"] = (
            "gencode_gene_flanking_window" if gene_flank_bp > 0 else "gencode_gene_interval_overlap"
        )
        if not gene_resolution["resolved_genes"]:
            return _out_of_scope(
                reason="no_requested_genes_resolved_in_gencode",
                query_scope=query_scope,
                observations={"unresolved_genes": gene_resolution["unresolved_genes"]},
            )
        gene_intervals = _intervals_from_gene_resolution(gene_resolution, gene_flank_bp=gene_flank_bp)
        intervals = _intersect_intervals(intervals, gene_intervals) if intervals is not None else gene_intervals

    if metadata.get("scope") == "partial_chromosomes":
        covered = metadata["requested_chromosomes"]
        query_scope["matched_chromosomes"] = covered
        included = {personal_store.CHROM_TO_CODE[item] for item in covered}
        if intervals and any(item[0] not in included for item in intervals):
            return _out_of_scope(
                reason="chromosome_not_materialized",
                query_scope=query_scope,
                observations={"matched_chromosomes": covered},
            )

    # 2. Optional local gene-constraint filter (LOEUF <= max_gene_loeuf).
    constrained_matcher: Callable[[int, int], list[tuple[str, int, int]]] | None = None
    constrained_gene_count: int | None = None
    if max_gene_loeuf is not None:
        constrained_map = local_context.constrained_gene_metrics(max_gene_loeuf)
        if constrained_map is None:
            return _missing_library_response(
                gene_constraint.LIBRARY_ID,
                intent="filtering personal effect predictions to loss-of-function constrained genes",
                query_scope=query_scope,
            )
        gencode_library = f"gencode-{genome_build.lower()}"
        gencode_gtf = _installed_gencode_or_none(genome_build)
        if gencode_gtf is None:
            return _missing_library_response(
                gencode_library,
                intent="mapping constrained genes to GRCh38 intervals for personal effect prediction filtering",
                query_scope=query_scope,
            )
        constrained_gene_count = len(constrained_map)
        constrained_intervals = local_context.gencode_intervals_for_gene_set(
            gencode_gtf, set(constrained_map), flank_bp=gene_flank_bp
        )
        constrained_matcher = local_context.build_interval_matcher(constrained_intervals)
        consulted_sources.extend([gene_constraint.LIBRARY_ID, gencode_library])
        query_scope["gene_flank_bp"] = gene_flank_bp

    # 3. Optional local ENCODE cCRE regulatory-only filter.
    encode_bed_for_filter: Path | None = None
    if regulatory_only:
        encode_library = f"encode-ccre-{genome_build.lower()}"
        encode_bed_for_filter = default_encode_ccre_bed_path(genome_build)
        if encode_bed_for_filter is None or not encode_bed_for_filter.is_file():
            return _missing_library_response(
                encode_library,
                intent="filtering personal effect predictions to ENCODE candidate cis-regulatory elements",
                query_scope=query_scope,
            )
        consulted_sources.append(encode_library)

    # 4. Optional offline ClinVar & local population frequency cross-reference.
    clinvar_index, clinvar_state = _load_local_clinvar_index(clinvar_matches_path)
    if clinvar_state == "attached":
        consulted_sources.append("local_clinvar_matches")
    elif clinvar_filter != "any":
        return _clinvar_not_materialized_response(
            clinvar_filter=clinvar_filter,
            clinvar_state=clinvar_state,
            query_scope=query_scope,
        )

    local_pop_freqs, local_pop_state = local_context.load_local_population_frequencies(
        evidence_db, genome_build=genome_build
    )
    if local_pop_state == "attached":
        consulted_sources.append("local_population_frequencies")

    # 5. Cursor verification.
    cursor_prefix = _cursor_digest(
        agi_snapshot_id=metadata.get("agi_snapshot_id"),
        source_fingerprint=metadata.get("source_fingerprint"),
        query_scope=query_scope,
    )
    offset = 0
    if cursor is not None:
        token, sep, pos_text = cursor.partition(".")
        if not sep or token != cursor_prefix or not pos_text.isdecimal() or int(pos_text) < 1:
            raise InvalidPredictionCursor(
                "Cursor does not match this genome snapshot, prediction release, or query parameters."
            )
        offset = int(pos_text)

    # 6. Execute SQL query + composable offline post-filters.
    where_clauses = [_score_predicate(min_phred)]
    sql_params: list[Any] = [float(min_phred)]
    if min_raw_score is not None:
        where_clauses.append("raw_score >= ?")
        sql_params.append(float(min_raw_score))
    if pass_only:
        where_clauses.append("(flags & 1) = 1")
    if include_unreported_quality:
        where_clauses.append("(depth is null or depth >= ?)")
        where_clauses.append("(genotype_quality is null or genotype_quality >= ?)")
    else:
        where_clauses.append("(depth is not null and depth >= ?)")
        where_clauses.append("(genotype_quality is not null and genotype_quality >= ?)")
    sql_params.extend([int(min_depth), int(min_gq)])

    if intervals is not None and not intervals:
        matched_rows: list[JsonObject] = []
        total_matching = 0
        excluded_unreported = 0
        excluded_common = 0
    else:
        if intervals is not None:
            span_clauses = []
            for chrom_code, start, end, _sym, _gs, _ge in intervals:
                span_clauses.append("(chrom_code = ? and pos between ? and ?)")
                sql_params.extend([chrom_code, start, end])
            where_clauses.append("(" + " or ".join(span_clauses) + ")")

        matched_rows, total_matching, excluded_unreported, excluded_common = _execute_store_query(
            store_file,
            where_clauses=where_clauses,
            sql_params=sql_params,
            clinvar_index=clinvar_index,
            clinvar_filter=clinvar_filter,
            local_pop_freqs=local_pop_freqs,
            max_population_frequency=max_population_frequency,
            intervals=intervals,
            constrained_matcher=constrained_matcher,
            encode_bed_for_filter=encode_bed_for_filter,
            gene_flank_bp=gene_flank_bp,
            offset=offset,
            limit=limit,
            sort_by=sort_by,
            min_phred=min_phred,
            pass_only=pass_only,
            include_unreported_quality=include_unreported_quality,
        )

    # 7. Optional local functional/regulatory/constraint enrichment on the returned page.
    local_context_sources: JsonObject | None = None
    optional_enrichment_libraries: list[str] = []
    if include_local_context:
        local_context_sources = local_context.enrich_variant_page(
            matched_rows,
            genome_build=genome_build,
            local_pop_freqs=local_pop_freqs,
            local_pop_state=local_pop_state,
            max_population_frequency=max_population_frequency,
        )
        for key, lib_name in (
            ("gencode", f"gencode-{genome_build.lower()}"),
            ("encode_ccre", f"encode-ccre-{genome_build.lower()}"),
            ("gnomad_gene_constraint", gene_constraint.LIBRARY_ID),
        ):
            if local_context_sources.get(key) == "attached" and lib_name not in consulted_sources:
                consulted_sources.append(lib_name)
            elif local_context_sources.get(key) == "not_installed":
                optional_enrichment_libraries.append(lib_name)

    has_more = (offset + len(matched_rows)) < total_matching
    next_cursor = f"{cursor_prefix}.{offset + limit}" if has_more else None
    coverage_state = "data_returned" if matched_rows else "in_scope_empty"

    next_actions = _build_next_actions(
        matched_rows=matched_rows,
        next_cursor=next_cursor,
        model=model,
        min_phred=min_phred,
        min_raw_score=min_raw_score,
        pass_only=pass_only,
        include_unreported_quality=include_unreported_quality,
        excluded_unreported=excluded_unreported,
        chrom=chrom,
        region=region,
        genes=genes,
        gene_flank_bp=gene_flank_bp,
        max_gene_loeuf=max_gene_loeuf,
        regulatory_only=regulatory_only,
        clinvar_filter=clinvar_filter,
        max_population_frequency=max_population_frequency,
        include_local_context=include_local_context,
        sort_by=sort_by,
        limit=limit,
    )

    result: JsonObject = {
        "status": "completed",
        "coverage_state": coverage_state,
        "evidence_kind": "computational_prediction",
        "model": avi_model_declaration(version=metadata.get("library_version")),
        "genome_build": genome_build,
        "library": metadata.get("library"),
        "library_version": metadata.get("library_version"),
        "distribution": metadata.get("distribution"),
        "agi_snapshot_id": metadata.get("agi_snapshot_id"),
        "snapshot_binding": binding,
        "materialization_scope": metadata.get("scope"),
        "query": query_scope,
        "clinvar_cross_reference": {
            "state": clinvar_state,
            "filter": clinvar_filter,
        },
        **({"local_context_sources": local_context_sources} if local_context_sources is not None else {}),
        **({"optional_enrichment_libraries": optional_enrichment_libraries} if optional_enrichment_libraries else {}),
        **({"gene_resolution": gene_resolution} if gene_resolution is not None else {}),
        **({"constrained_gene_count": constrained_gene_count} if constrained_gene_count is not None else {}),
        "total_matching_variants": total_matching,
        "returned_variant_count": len(matched_rows),
        "offset": offset,
        "truncated": has_more,
        **({"next_cursor": next_cursor} if next_cursor else {}),
        "variants": matched_rows,
        "score_summary": metadata.get("score_summary"),
        "coverage_audit": metadata.get("coverage_audit"),
    }

    observations: JsonObject = {
        "total_matching_variants": total_matching,
        "returned_variant_count": len(matched_rows),
        "snapshot_binding": binding,
        "clinvar_cross_reference_state": clinvar_state,
    }
    if excluded_unreported:
        observations["excluded_unreported_quality_count"] = excluded_unreported
    if excluded_common:
        observations["excluded_above_population_frequency_count"] = excluded_common

    envelope_fields: JsonObject = {
        "operation": QUERY_OPERATION,
        "query_scope": query_scope,
        "personal_context": _env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        "coverage": _env._coverage(
            libraries=[{"library": ALPHAGENOME_AVI_LIBRARY, "state": "complete"}],
            consulted_sources=list(dict.fromkeys(consulted_sources)),
        ),
        "observations": observations,
        "next_actions": next_actions,
    }
    guidance = [COMPUTATIONAL_GUIDANCE, COMPOSITE_MODEL_GUIDANCE, PHRED_RANK_GUIDANCE]
    if binding == "origin_snapshot_matched":
        guidance.append("origin_snapshot_matched:predictions_carried_across_portable_transfer")
    if max_population_frequency is not None and any(
        (row.get("population_frequency") or {}).get("state") == "frequency_not_reported" for row in matched_rows
    ):
        guidance.append("population_frequency_not_reported:fetch_population_frequency_before_calling_row_rare")

    if matched_rows:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.SCOPED_ANSWER_ONLY,
            guidance=guidance,
            **envelope_fields,
        )
    else:
        result["evidence_envelope"] = _env.empty_consulted_scope(
            guidance=[
                "not_observed_in_consulted_scope:do_not_read_missing_prediction_as_benign",
                COMPUTATIONAL_GUIDANCE,
            ],
            **envelope_fields,
        )
    return result


def _score_predicate(min_phred: float) -> str:
    # SQLite needs the literal partial-index predicate to use the index
    # for a higher, parameterized threshold.
    return "phred >= 10.0 and phred >= ?" if min_phred >= 10 else "phred >= ?"


def _execute_store_query(
    store_file: Path,
    *,
    where_clauses: list[str],
    sql_params: list[Any],
    clinvar_index: dict[tuple[str, int, str, str], JsonObject],
    clinvar_filter: str,
    local_pop_freqs: dict[tuple[str, int, str, str], list[JsonObject]],
    max_population_frequency: float | None,
    intervals: list[tuple[int, int, int, str | None, int, int]] | None,
    constrained_matcher: Callable[[int, int], list[tuple[str, int, int]]] | None,
    encode_bed_for_filter: Path | None,
    gene_flank_bp: int,
    offset: int,
    limit: int,
    sort_by: str,
    min_phred: float,
    pass_only: bool,
    include_unreported_quality: bool,
) -> tuple[list[JsonObject], int, int, int]:
    where_sql = " and ".join(where_clauses)
    order_sql = _ORDER_BY_SQL[sort_by]
    needs_python_filter = (
        clinvar_filter != "any"
        or max_population_frequency is not None
        or constrained_matcher is not None
        or encode_bed_for_filter is not None
    )

    with personal_store.open_readonly(store_file) as connection:
        excluded_unreported = 0
        if not include_unreported_quality:
            pass_sql = " and (flags & 1) = 1" if pass_only else ""
            row = connection.execute(
                f"select count(*) as n from allele_predictions where {_score_predicate(min_phred)}{pass_sql} "
                "and (depth is null or genotype_quality is null)",
                (float(min_phred),),
            ).fetchone()
            excluded_unreported = int(row["n"]) if row else 0

        if not needs_python_filter:
            total_row = connection.execute(
                f"select count(*) as n from allele_predictions where {where_sql}",
                sql_params,
            ).fetchone()
            total_matching = int(total_row["n"]) if total_row else 0
            rows = connection.execute(
                f"""
                select chrom_code, pos, allele_code, raw_score, phred,
                       flags, depth, genotype_quality, genotype, filter, observation_count
                from allele_predictions
                where {where_sql}
                order by {order_sql}
                limit ? offset ?
                """,
                [*sql_params, int(limit), int(offset)],
            ).fetchall()
            formatted = [
                _format_row(row, clinvar_index=clinvar_index, intervals=intervals, gene_flank_bp=gene_flank_bp)
                for row in rows
            ]
            return formatted, total_matching, excluded_unreported, 0

        # Stream ordered rows and apply composable offline filters cleanly.
        sql_rows = connection.execute(
            f"""
            select chrom_code, pos, allele_code, raw_score, phred,
                   flags, depth, genotype_quality, genotype, filter, observation_count
            from allele_predictions
            where {where_sql}
            order by {order_sql}
            """,
            sql_params,
        ).fetchall()

    # First apply fast in-memory filters (ClinVar, local AF, constrained gene intervals).
    survivors: list[tuple[Any, list[tuple[str, int, int]] | None]] = []
    excluded_common = 0
    for row in sql_rows:
        chrom_code = int(row["chrom_code"])
        chrom = personal_store.CODE_TO_CHROM[chrom_code]
        pos = int(row["pos"])
        ref, alt = personal_store.CODE_TO_ALLELE[int(row["allele_code"])]
        allele_key = (chrom, pos, ref, alt)

        cv = clinvar_index.get(allele_key)
        if not _passes_clinvar_filter(cv, clinvar_filter):
            continue

        if max_population_frequency is not None:
            known_afs = [float(item["allele_frequency"]) for item in local_pop_freqs.get(allele_key, ())]
            if cv is not None:
                known_afs.extend(float(item["allele_frequency"]) for item in (cv.get("reported_frequencies") or ()))
            if known_afs and max(known_afs) >= max_population_frequency:
                excluded_common += 1
                continue

        constrained_hits: list[tuple[str, int, int]] | None = None
        if constrained_matcher is not None:
            constrained_hits = constrained_matcher(chrom_code, pos)
            if not constrained_hits:
                continue

        survivors.append((row, constrained_hits))

    # Optional ENCODE cCRE regulatory-only filter (single pass over surviving positions).
    if encode_bed_for_filter is not None and survivors:
        pos_by_chrom: dict[str, list[int]] = {}
        for row, _hits in survivors:
            chrom = personal_store.CODE_TO_CHROM[int(row["chrom_code"])]
            pos_by_chrom.setdefault(chrom, []).append(int(row["pos"]))
        ccre_hits = local_context.ccre_overlaps_for_positions(encode_bed_for_filter, pos_by_chrom)
        survivors = [
            (row, hits)
            for row, hits in survivors
            if (personal_store.CODE_TO_CHROM[int(row["chrom_code"])], int(row["pos"])) in ccre_hits
        ]

    total_matching = len(survivors)
    page_slice = survivors[offset : offset + limit]
    formatted_page = [
        _format_row(
            row,
            clinvar_index=clinvar_index,
            intervals=intervals,
            constrained_hits=hits,
            gene_flank_bp=gene_flank_bp,
        )
        for row, hits in page_slice
    ]
    return formatted_page, total_matching, excluded_unreported, excluded_common


def _format_row(
    row: Any,
    *,
    clinvar_index: dict[tuple[str, int, str, str], JsonObject],
    intervals: list[tuple[int, int, int, str | None, int, int]] | None,
    gene_flank_bp: int,
    constrained_hits: list[tuple[str, int, int]] | None = None,
) -> JsonObject:
    chrom_code = int(row["chrom_code"])
    chrom = personal_store.CODE_TO_CHROM[chrom_code]
    pos = int(row["pos"])
    ref, alt = personal_store.CODE_TO_ALLELE[int(row["allele_code"])]
    is_pass, has_conflict = personal_store.decode_flags(int(row["flags"]))
    phred = round(float(row["phred"]), 4)
    raw_score = round(float(row["raw_score"]), 6)

    entry: JsonObject = {
        "chrom": chrom,
        "pos": pos,
        "ref": ref,
        "alt": alt,
        "observation": {
            "genotype": row["genotype"],
            "filter": row["filter"],
            "is_pass": is_pass,
            "depth": row["depth"],
            "genotype_quality": row["genotype_quality"],
            "observation_count": int(row["observation_count"]),
            "has_conflict": has_conflict,
        },
        "prediction": {
            "model": ALPHAGENOME_AVI,
            "raw_score": raw_score,
            "phred": phred,
            "genome_wide_top_fraction_approx": round(10.0 ** (-phred / 10.0), 8),
        },
    }
    cv = clinvar_index.get((chrom, pos, ref, alt))
    if cv is not None:
        entry["clinvar"] = {k: v for k, v in cv.items() if k != "reported_frequencies"}

    assocs: list[JsonObject] = []
    seen_symbols: set[str] = set()
    if intervals:
        for item in _gene_associations_for_pos(chrom_code, pos, intervals, gene_flank_bp):
            seen_symbols.add(str(item["symbol"]))
            assocs.append(item)
    if constrained_hits:
        for symbol, g_start, g_end in constrained_hits:
            if symbol in seen_symbols:
                continue
            seen_symbols.add(symbol)
            assocs.append(_gene_assoc_dict(symbol, pos, g_start, g_end, gene_flank_bp))
    if assocs:
        entry["gene_associations"] = assocs
    return entry


def _gene_assoc_dict(symbol: str, pos: int, g_start: int, g_end: int, gene_flank_bp: int) -> JsonObject:
    if g_start <= pos <= g_end:
        distance = 0
        basis = "gencode_gene_interval_overlap"
    else:
        distance = min(abs(pos - g_start), abs(pos - g_end))
        basis = "gencode_gene_flanking_window"
    return {
        "symbol": symbol,
        "match_basis": basis,
        "flank_bp": gene_flank_bp,
        "distance_bp": distance,
        "regulatory_target_established": False,
    }


def _gene_associations_for_pos(
    chrom_code: int,
    pos: int,
    intervals: list[tuple[int, int, int, str | None, int, int]],
    gene_flank_bp: int,
) -> list[JsonObject]:
    seen: set[str] = set()
    associations: list[JsonObject] = []
    for i_chrom, start, end, symbol, g_start, g_end in intervals:
        if symbol is None or i_chrom != chrom_code or not (start <= pos <= end) or symbol in seen:
            continue
        seen.add(symbol)
        associations.append(_gene_assoc_dict(symbol, pos, g_start, g_end, gene_flank_bp))
    return associations


def _intervals_from_gene_resolution(
    gene_resolution: JsonObject, *, gene_flank_bp: int
) -> list[tuple[int, int, int, str | None, int, int]]:
    out: list[tuple[int, int, int, str | None, int, int]] = []
    for span in gene_resolution["intervals"]:
        canonical = canonical_nuclear_chrom(str(span["chrom"]))
        if canonical is None:
            continue
        symbol = str(span.get("gene") or span.get("gene_symbol") or "")
        g_start = int(span["start"])
        g_end = int(span["end"])
        out.append(
            (
                personal_store.CHROM_TO_CODE[canonical],
                max(1, g_start - gene_flank_bp),
                g_end + gene_flank_bp,
                symbol,
                g_start,
                g_end,
            )
        )
    return out


def _installed_gencode_or_none(genome_build: str) -> Path | None:
    gencode_library = f"gencode-{genome_build.lower()}"
    status = library_manager.status(gencode_library)
    if not status.get("installed"):
        return None
    gtf = default_gencode_gtf_path(genome_build)
    return gtf if gtf is not None and gtf.is_file() else None


def _load_local_clinvar_index(
    matches_path: Path | None,
) -> tuple[dict[tuple[str, int, str, str], JsonObject], str]:
    if matches_path is None or not matches_path.is_file():
        return {}, "not_materialized"
    index: dict[tuple[str, int, str, str], JsonObject] = {}
    try:
        with matches_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                text = line.strip()
                if not text:
                    continue
                payload = json.loads(text)
                cv = payload.get("clinvar") or {}
                canonical = canonical_nuclear_chrom(str(cv.get("chrom") or ""))
                if not canonical:
                    continue
                pos = int(cv["pos"])
                ref = str(cv["ref"]).upper()
                alt = str(cv["alt"]).upper()
                info = cv.get("info") or {}
                sig = cv.get("clinical_significance")
                index[(canonical, pos, ref, alt)] = {
                    "clinvar_id": cv.get("clinvar_id"),
                    "clinical_significance": sig,
                    "classification_class": clinvar_classification_class(sig, info),
                    "review_status": cv.get("review_status"),
                    "conditions": cv.get("conditions"),
                    "genes": cv.get("gene_info"),
                    "reported_frequencies": clinvar_reported_frequencies(info),
                }
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        return {}, "unreadable"
    return index, "attached"


def _passes_clinvar_filter(cv: JsonObject | None, clinvar_filter: str) -> bool:
    if clinvar_filter == "any":
        return True
    if clinvar_filter == "unclassified_only":
        return cv is None
    if clinvar_filter == "matched_only":
        return cv is not None
    if clinvar_filter == "vus_or_conflicting":
        return cv is not None and cv.get("classification_class") in {
            UNCERTAIN,
            CONFLICTING,
            CONFLICTING_WITH_PATHOGENIC,
        }
    return True


def _parse_region(region: str) -> tuple[str, int, int]:
    match = _REGION_RE.fullmatch(region.strip())
    if not match:
        raise ValueError("region must have the form chr1:100000-200000 (or 1:100000-200000)")
    canonical = canonical_nuclear_chrom(match.group(1))
    if canonical is None:
        raise ValueError(f"region chromosome {match.group(1)!r} is outside nuclear AVI scope")
    start, end = int(match.group(2)), int(match.group(3))
    if start < 1 or end < start:
        raise ValueError("region start must be >= 1 and end must be >= start")
    return canonical, start, end


def _intersect_intervals(
    base: list[tuple[int, int, int, str | None, int, int]],
    genes: list[tuple[int, int, int, str | None, int, int]],
) -> list[tuple[int, int, int, str | None, int, int]]:
    out: list[tuple[int, int, int, str | None, int, int]] = []
    for b_chrom, b_start, b_end, _, _, _ in base:
        for g_chrom, g_start, g_end, sym, orig_start, orig_end in genes:
            if b_chrom != g_chrom:
                continue
            lo = max(b_start, g_start)
            hi = min(b_end, g_end)
            if lo <= hi:
                out.append((b_chrom, lo, hi, sym, orig_start, orig_end))
    return out


def _cursor_digest(*, agi_snapshot_id: Any, source_fingerprint: Any, query_scope: JsonObject) -> str:
    payload = json.dumps(
        {
            "agi_snapshot_id": agi_snapshot_id,
            "source_fingerprint": source_fingerprint,
            "query": query_scope,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _build_next_actions(
    *,
    matched_rows: list[JsonObject],
    next_cursor: str | None,
    model: str,
    min_phred: float,
    min_raw_score: float | None,
    pass_only: bool,
    include_unreported_quality: bool,
    excluded_unreported: int,
    chrom: str | None,
    region: str | None,
    genes: list[str] | None,
    gene_flank_bp: int,
    max_gene_loeuf: float | None,
    regulatory_only: bool,
    clinvar_filter: str,
    max_population_frequency: float | None,
    include_local_context: bool,
    sort_by: str,
    limit: int,
) -> list[JsonObject]:
    actions: list[JsonObject] = []
    if next_cursor:
        next_params: JsonObject = {
            "model": model,
            "min_phred": min_phred,
            "pass_only": pass_only,
            "limit": limit,
            "cursor": next_cursor,
        }
        if min_raw_score is not None:
            next_params["min_raw_score"] = min_raw_score
        if include_unreported_quality:
            next_params["include_unreported_quality"] = True
        if chrom:
            next_params["chrom"] = chrom
        if region:
            next_params["region"] = region
        if genes:
            next_params["genes"] = list(genes)
            next_params["gene_flank_bp"] = gene_flank_bp
        if max_gene_loeuf is not None:
            next_params["max_gene_loeuf"] = max_gene_loeuf
            next_params["gene_flank_bp"] = gene_flank_bp
        if regulatory_only:
            next_params["regulatory_only"] = True
        if clinvar_filter != "any":
            next_params["clinvar_filter"] = clinvar_filter
        if max_population_frequency is not None:
            next_params["max_population_frequency"] = max_population_frequency
        if not include_local_context:
            next_params["include_local_context"] = False
        if sort_by != "phred":
            next_params["sort_by"] = sort_by
        actions.append(
            {
                "action": "read_next_prediction_page",
                "operation": QUERY_OPERATION,
                "params": next_params,
            }
        )
    if not matched_rows and excluded_unreported > 0 and not include_unreported_quality:
        actions.append(
            {
                "action": "retry_including_calls_without_dp_or_gq",
                "operation": QUERY_OPERATION,
                "params": {
                    "model": model,
                    "min_phred": min_phred,
                    "include_unreported_quality": True,
                },
            }
        )
    if matched_rows:
        top = matched_rows[0]
        actions.append(
            {
                "action": "inspect_top_candidate_allele_context",
                "operation": "variant.gather_allele_context",
                "params": {
                    "chrom": top["chrom"],
                    "pos": top["pos"],
                    "ref": top["ref"],
                    "alt": top["alt"],
                },
            }
        )
        if max_population_frequency is not None and any(
            (row.get("population_frequency") or {}).get("state") == "frequency_not_reported"
            for row in matched_rows
        ):
            actions.append(
                {
                    "action": "fetch_population_frequency_for_top_candidate",
                    "operation": "gnomad.fetch_population_frequency",
                    "params": {
                        "chrom": top["chrom"],
                        "pos": top["pos"],
                        "ref": top["ref"],
                        "alt": top["alt"],
                    },
                }
            )
    return actions


def _missing_library_response(library_id: str, *, intent: str, query_scope: JsonObject) -> JsonObject:
    missing = library_manager.missing_request(
        library_id,
        operation=QUERY_OPERATION,
        intent=intent,
    )
    result: JsonObject = {
        "status": "requires_library_install",
        "missing_library": missing["missing_library"],
        "how_it_helps": missing.get("how_it_helps"),
        "ask_user": missing.get("ask_user"),
    }
    result["evidence_envelope"] = _env.missing_library(
        operation=QUERY_OPERATION,
        library=library_id,
        library_status_payload=missing["missing_library"],
        query_scope=query_scope,
        personal_context=_env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        intent=missing.get("intent"),
        guidance=["blocked_missing_library:ask_user_to_install"],
    )
    return result


def _snapshot_mismatch_response(
    *,
    model: str,
    metadata: JsonObject,
    current_snapshot: str | None,
    binding: str,
    query_scope: JsonObject,
) -> JsonObject:
    result: JsonObject = {
        "status": "materialization_stale",
        "coverage_state": "out_of_scope_for_input",
        "reason": "personal_prediction_store_snapshot_mismatch",
        "stored_agi_snapshot_id": metadata.get("agi_snapshot_id"),
        "current_agi_snapshot_id": current_snapshot,
    }
    result["evidence_envelope"] = _env.not_assessed(
        operation=QUERY_OPERATION,
        reason="personal_prediction_store_snapshot_mismatch",
        query_scope=query_scope,
        personal_context=_env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        observations={
            "binding": binding,
            "stored_agi_snapshot_id": metadata.get("agi_snapshot_id"),
            "current_agi_snapshot_id": current_snapshot,
        },
        next_actions=[
            {
                "action": "rematerialize_personal_effect_predictions",
                "operation": MATERIALIZE_OPERATION,
                "params": {"model": model, "force": True},
            }
        ],
        guidance=["personal_prediction_store_snapshot_mismatch:rematerialize_for_current_agi_snapshot"],
    )
    return result


def _clinvar_not_materialized_response(
    *, clinvar_filter: str, clinvar_state: str, query_scope: JsonObject
) -> JsonObject:
    not_ready: JsonObject = {
        "status": "not_materialized",
        "coverage_state": "out_of_scope_for_input",
        "reason": "clinvar_matches_required_for_clinvar_filter",
        "clinvar_filter": clinvar_filter,
    }
    not_ready["evidence_envelope"] = _env.not_assessed(
        operation=QUERY_OPERATION,
        reason="clinvar_matches_required_for_clinvar_filter",
        query_scope=query_scope,
        personal_context=_env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        observations={"clinvar_cross_reference_state": clinvar_state, "clinvar_filter": clinvar_filter},
        next_actions=[
            {
                "action": "match_clinvar_variants",
                "operation": "clinvar.match_variants",
                "params": {},
            }
        ],
        guidance=["clinvar_matches_not_materialized:run_clinvar_match_variants_before_filtering"],
    )
    return not_ready


def _not_materialized_response(
    *,
    model: str,
    metadata: JsonObject | None,
    query_scope: JsonObject,
) -> JsonObject:
    lib_status = library_manager.status(ALPHAGENOME_AVI_LIBRARY)
    if not lib_status.get("installed"):
        return _missing_library_response(
            ALPHAGENOME_AVI_LIBRARY,
            intent="materializing and querying personal GRCh38 AlphaGenome Variant Impact (AVI) predictions locally",
            query_scope=query_scope,
        )

    in_progress = bool(metadata and metadata.get("materialization_status") == "in_progress")
    status = "materialization_incomplete" if in_progress else "not_materialized"
    result = {
        "status": status,
        "model": model,
        "library": ALPHAGENOME_AVI_LIBRARY,
        **({"completed_chromosomes": metadata.get("completed_chromosomes")} if in_progress and metadata else {}),
    }
    result["evidence_envelope"] = _env.not_assessed(
        operation=QUERY_OPERATION,
        reason=status,
        query_scope=query_scope,
        personal_context=_env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        coverage=_env._coverage(
            libraries=[{"library": ALPHAGENOME_AVI_LIBRARY, "state": "materializing" if in_progress else "not_materialized"}],
            consulted_sources=["active_genome_index"],
        ),
        observations={"materialization_status": status},
        next_actions=[
            {
                "action": "materialize_personal_effect_predictions",
                "operation": MATERIALIZE_OPERATION,
                "params": {"model": model},
            }
        ],
        guidance=["personal_predictions_not_materialized:run_variant_match_effect_predictions"],
    )
    return result


def _out_of_scope(*, reason: str, query_scope: JsonObject, observations: JsonObject) -> JsonObject:
    result: JsonObject = {
        "status": "out_of_scope_for_input",
        "coverage_state": "out_of_scope_for_input",
        "reason": reason,
        **observations,
    }
    result["evidence_envelope"] = _env.not_assessed(
        operation=QUERY_OPERATION,
        reason=reason,
        query_scope=query_scope,
        personal_context=_env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        observations=observations,
        guidance=["out_of_scope_for_input:check_query_parameters_and_model_scope"],
    )
    return result
