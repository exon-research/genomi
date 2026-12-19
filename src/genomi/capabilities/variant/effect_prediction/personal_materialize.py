"""Offline materialization of personal variant effect predictions bound to an AGI snapshot.

Streams observed SNV alleles through ``ActiveGenomeIndexReader``, matches them
locally against an installed public prediction library (starting with
AlphaGenome AVI for GRCh38), and writes a compact, snapshot-bound personal
prediction store beside the Active Genome Index. Supports idempotent reuse,
sub-chromosome parallel Tabix sharding with packed 64-bit IPC, and
per-chromosome resume after interruption.
"""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from ....active_genome_index.reader import ActiveGenomeIndexReader
from ....active_genome_index.snv_observations import (
    NUCLEAR_CONTIG_SET,
    ObservedSnvAllele,
    SnvObservationAudit,
    canonical_nuclear_chrom,
)
from ....evidence import envelope as _env
from ....runtime.background_jobs import report_job_progress
from ....runtime.external import utc_now
from ....runtime.libraries import manager as library_manager
from . import avi_source, personal_store
from .models import (
    ALPHAGENOME_AVI,
    ALPHAGENOME_AVI_LIBRARY,
    avi_model_declaration,
)

JsonObject = dict[str, Any]

MATERIALIZE_OPERATION = "variant.match_effect_predictions"
QUERY_OPERATION = "variant.query_effect_predictions"
SUPPORTED_PERSONAL_MODELS = (ALPHAGENOME_AVI,)

COMPOSITE_MODEL_GUIDANCE = "composite_prediction_model:do_not_double_count_dependent_sources"
PHRED_RANK_GUIDANCE = "prediction_score_is_genome_wide_rank:do_not_interpret_phred_as_disease_probability"
COMPUTATIONAL_GUIDANCE = "computational_prediction:do_not_report_as_clinical_classification"
MAX_PARALLEL_WORKERS = 16
_AUTO_PARALLEL_MIN_FILE_BYTES = 10 * 1024 * 1024  # 10 MiB
_SHARD_SPAN_BP = 50_000_000  # 50 Mb sub-chromosome parallel chunks
_SHARD_MIN_ALLELES = 10_000


def _match_tabix_shard_worker(
    avi_path_str: str,
    chrom: str,
    packed_alleles: bytes,
    start_pos: int | None,
    end_pos: int | None,
) -> tuple[str, list[tuple[int, str, str, float, float]], int, int]:
    """Top-level picklable worker using compact 64-bit packed allele IPC."""
    targets = personal_store.unpack_alleles_ipc(packed_alleles)
    res = avi_source.match_chromosome_tabix(
        Path(avi_path_str),
        chrom,
        targets,
        start_pos=start_pos,
        end_pos=end_pos,
    )
    compact_scores = [
        (score.pos, score.ref, score.alt, score.raw_score, score.phred)
        for score in res.scores.values()
    ]
    return (
        chrom,
        compact_scores,
        res.reference_mismatch_alleles,
        res.unmatched_in_scope_alleles,
    )


def _shard_chromosome_alleles(
    chrom: str,
    alleles: dict[tuple[int, str, str], ObservedSnvAllele],
    *,
    enable_sharding: bool,
) -> list[tuple[str, bytes, int | None, int | None]]:
    """Split large chromosomes into ~50 Mb genomic shards to eliminate parallel tail stragglers."""
    if not enable_sharding or len(alleles) < _SHARD_MIN_ALLELES:
        return [(chrom, personal_store.pack_alleles_ipc(alleles), None, None)]
    min_pos = min(pos for pos, _r, _a in alleles)
    max_pos = max(pos for pos, _r, _a in alleles)
    if (max_pos - min_pos) <= _SHARD_SPAN_BP:
        return [(chrom, personal_store.pack_alleles_ipc(alleles), None, None)]

    buckets: dict[int, list[tuple[int, str, str]]] = {}
    for key in alleles:
        bucket_idx = (key[0] - min_pos) // _SHARD_SPAN_BP
        buckets.setdefault(bucket_idx, []).append(key)
    shards: list[tuple[str, bytes, int | None, int | None]] = []
    for bucket_idx in sorted(buckets):
        keys = buckets[bucket_idx]
        lo = min(k[0] for k in keys)
        hi = max(k[0] for k in keys)
        shards.append((chrom, personal_store.pack_alleles_ipc(keys), lo, hi))
    return shards


def _resolve_worker_count(
    requested: int | None,
    *,
    task_count: int,
    file_size_bytes: int,
) -> int:
    if task_count <= 1:
        return 1
    if requested is not None:
        return max(1, min(int(requested), MAX_PARALLEL_WORKERS, task_count))
    if file_size_bytes < _AUTO_PARALLEL_MIN_FILE_BYTES:
        return 1
    return max(1, min(8, os.cpu_count() or 1, task_count))


def materialize_effect_predictions(
    reader: ActiveGenomeIndexReader,
    *,
    agi_work_dir: str | Path,
    model: str = ALPHAGENOME_AVI,
    genome_build: str | None = None,
    chromosomes: list[str] | None = None,
    parallel_workers: int | None = None,
    force: bool = False,
) -> JsonObject:
    """Match an approved AGI's observed SNVs against a local prediction library offline."""
    if model not in SUPPORTED_PERSONAL_MODELS:
        return _out_of_scope(
            reason="unsupported_prediction_model",
            query_scope={"model": model},
            observations={"supported_models": list(SUPPORTED_PERSONAL_MODELS)},
        )

    effective_build = str(genome_build or reader.genome_build or "GRCh38").strip()
    requested_chroms = _normalize_chromosomes(chromosomes)
    query_scope: JsonObject = {
        "model": model,
        "genome_build": effective_build,
        "scope": "partial_chromosomes" if requested_chroms is not None else "whole_genome",
        **({"chromosomes": requested_chroms} if requested_chroms is not None else {}),
    }

    if effective_build != "GRCh38":
        return _out_of_scope(
            reason="genome_build_outside_model_scope",
            query_scope=query_scope,
            observations={
                "genome_build": effective_build,
                "supported_genome_builds": ["GRCh38"],
            },
        )

    lib_status = library_manager.status(ALPHAGENOME_AVI_LIBRARY)
    if not lib_status.get("installed"):
        missing = library_manager.missing_request(
            ALPHAGENOME_AVI_LIBRARY,
            operation=MATERIALIZE_OPERATION,
            intent="locally matching personal GRCh38 SNVs against AlphaGenome Variant Impact (AVI) scores",
        )
        result: JsonObject = {
            "status": "requires_library_install",
            "model": model,
            "missing_library": missing["missing_library"],
            "how_it_helps": missing.get("how_it_helps"),
            "ask_user": missing.get("ask_user"),
        }
        result["evidence_envelope"] = _env.missing_library(
            operation=MATERIALIZE_OPERATION,
            library=ALPHAGENOME_AVI_LIBRARY,
            library_status_payload=missing["missing_library"],
            query_scope=query_scope,
            personal_context=_env._personal_context(uses_personal_dna=True, source="active_genome_index"),
            intent=missing.get("intent"),
            guidance=["blocked_missing_library:ask_user_to_install"],
        )
        return result

    avi_path = Path(str(lib_status["required_paths"][0]))
    source_meta = avi_source.avi_source_identity(avi_path)
    agi_snapshot_id = reader.verified_snapshot_id
    agi_artifact_sha256 = reader.verified_artifact_sha256
    agi_origin_snapshot_id = reader.agi_origin_snapshot_id()

    store_file = personal_store.store_path(agi_work_dir, model)
    existing_meta = personal_store.read_metadata(store_file)

    if not force and _is_reusable_completed(
        existing_meta,
        agi_snapshot_id=agi_snapshot_id,
        agi_origin_snapshot_id=agi_origin_snapshot_id,
        source_fingerprint=source_meta["source_fingerprint"],
        requested_chroms=requested_chroms,
    ):
        assert existing_meta is not None
        return _completed_response(
            materialization_state="already_current",
            metadata=existing_meta,
            store_file=store_file,
            query_scope=query_scope,
        )

    resuming = (
        not force
        and existing_meta is not None
        and existing_meta.get("materialization_status") == "in_progress"
        and existing_meta.get("agi_snapshot_id") == agi_snapshot_id
        and existing_meta.get("source_fingerprint") == source_meta["source_fingerprint"]
        and existing_meta.get("requested_chromosomes") == requested_chroms
    )
    completed_chroms: list[str] = (
        list(existing_meta.get("completed_chromosomes") or []) if resuming and existing_meta else []
    )
    completed_set = set(completed_chroms)

    audit = SnvObservationAudit()
    chrom_filter = set(requested_chroms) if requested_chroms is not None else None
    is_tabix = avi_source.has_tabix_index(avi_path)

    base_metadata: JsonObject = {
        "schema_version": personal_store.STORE_SCHEMA_VERSION,
        "model": model,
        "library": ALPHAGENOME_AVI_LIBRARY,
        "library_version": source_meta["version"],
        "library_retrieved_at": source_meta.get("retrieved_at"),
        "source_fingerprint": source_meta["source_fingerprint"],
        "source_tabix_indexed": source_meta["tabix_indexed"],
        "genome_build": effective_build,
        "agi_snapshot_id": agi_snapshot_id,
        "agi_artifact_sha256": agi_artifact_sha256,
        "agi_origin_snapshot_id": agi_origin_snapshot_id,
        "scope": "partial_chromosomes" if requested_chroms is not None else "whole_genome",
        "requested_chromosomes": requested_chroms,
        "materialization_status": "in_progress",
        "completed_chromosomes": completed_chroms,
    }

    prev_audit = (existing_meta or {}).get("coverage_audit") if resuming else {}
    ref_mismatches = int((prev_audit or {}).get("reference_mismatch_alleles") or 0)
    unmatched_in_scope = int((prev_audit or {}).get("unmatched_in_scope_alleles") or 0)

    with personal_store.open_writable(store_file, bulk_mode=True) as connection:
        if not resuming:
            personal_store.drop_query_indexes(connection)
            personal_store.reset_predictions(connection)
            completed_chroms = []
            completed_set = set()
            ref_mismatches = 0
            unmatched_in_scope = 0
        personal_store.write_metadata(connection, {**base_metadata, "completed_chromosomes": completed_chroms})
        connection.commit()

        want_parallel = is_tabix and (
            (parallel_workers is not None and parallel_workers > 1)
            or (parallel_workers is None and int(source_meta.get("size_bytes") or 0) >= _AUTO_PARALLEL_MIN_FILE_BYTES)
        )

        if is_tabix and not want_parallel:
            # Streaming single-chromosome memory footprint: match & commit as each chromosome streams from AGI.
            for chrom, alleles in reader.iter_observed_snv_alleles_by_chrom(
                chromosomes=chrom_filter,
                audit=audit,
            ):
                if chrom in completed_set:
                    continue
                match_res = avi_source.match_chromosome_tabix(avi_path, chrom, set(alleles))
                _commit_chromosome(connection, chrom, alleles, match_res.scores)
                ref_mismatches += match_res.reference_mismatch_alleles
                unmatched_in_scope += match_res.unmatched_in_scope_alleles
                completed_chroms.append(chrom)
                personal_store.write_metadata(
                    connection,
                    {
                        "completed_chromosomes": completed_chroms,
                        "coverage_audit": _build_coverage_audit(
                            audit,
                            matched_count=None,
                            ref_mismatches=ref_mismatches,
                            unmatched_in_scope=unmatched_in_scope,
                        ),
                    },
                )
                connection.commit()
                report_job_progress(
                    {
                        "phase": "matching_chromosomes",
                        "model": model,
                        "completed_chromosomes": len(completed_chroms),
                        "last_chromosome": chrom,
                    }
                )
        else:
            obs_by_chrom: dict[str, dict[tuple[int, str, str], ObservedSnvAllele]] = {}
            for chrom, alleles in reader.iter_observed_snv_alleles_by_chrom(
                chromosomes=chrom_filter,
                audit=audit,
            ):
                if chrom not in completed_set:
                    obs_by_chrom[chrom] = alleles

            if is_tabix and obs_by_chrom:
                shards: list[tuple[str, bytes, int | None, int | None]] = []
                remaining_shards: dict[str, int] = {}
                for chrom, alleles in obs_by_chrom.items():
                    chrom_shards = _shard_chromosome_alleles(chrom, alleles, enable_sharding=True)
                    shards.extend(chrom_shards)
                    remaining_shards[chrom] = len(chrom_shards)

                workers = _resolve_worker_count(
                    parallel_workers,
                    task_count=len(shards),
                    file_size_bytes=int(source_meta.get("size_bytes") or 0),
                )
                accum_scores: dict[str, dict[tuple[int, str, str], avi_source.AviScore]] = {
                    chrom: {} for chrom in obs_by_chrom
                }
                total_chroms = len(completed_chroms) + len(obs_by_chrom)
                report_job_progress(
                    {
                        "phase": "matching_chromosomes",
                        "model": model,
                        "completed_chromosomes": len(completed_chroms),
                        "total_chromosomes": total_chroms,
                        "percent_complete": round(100.0 * len(completed_chroms) / max(1, total_chroms), 1),
                        "parallel_workers": workers,
                    }
                )
                with ProcessPoolExecutor(max_workers=workers) as pool:
                    futures = [
                        pool.submit(_match_tabix_shard_worker, str(avi_path), chrom, packed, lo, hi)
                        for chrom, packed, lo, hi in shards
                    ]
                    for future in as_completed(futures):
                        chrom, compact_scores, shard_ref_mm, shard_unmatched = future.result()
                        ref_mismatches += shard_ref_mm
                        unmatched_in_scope += shard_unmatched
                        bucket = accum_scores[chrom]
                        for pos, ref, alt, raw_score, phred in compact_scores:
                            bucket[(pos, ref, alt)] = avi_source.AviScore(
                                chrom=chrom,
                                pos=pos,
                                ref=ref,
                                alt=alt,
                                raw_score=raw_score,
                                phred=phred,
                            )
                        remaining_shards[chrom] -= 1
                        if remaining_shards[chrom] == 0:
                            alleles_for_chrom = obs_by_chrom.pop(chrom)
                            scores_for_chrom = accum_scores.pop(chrom)
                            _commit_chromosome(connection, chrom, alleles_for_chrom, scores_for_chrom)
                            completed_chroms.append(chrom)
                            personal_store.write_metadata(
                                connection,
                                {
                                    "completed_chromosomes": completed_chroms,
                                    "coverage_audit": _build_coverage_audit(
                                        audit,
                                        matched_count=None,
                                        ref_mismatches=ref_mismatches,
                                        unmatched_in_scope=unmatched_in_scope,
                                    ),
                                },
                            )
                            connection.commit()
                            report_job_progress(
                                {
                                    "phase": "matching_chromosomes",
                                    "model": model,
                                    "completed_chromosomes": len(completed_chroms),
                                    "total_chromosomes": total_chroms,
                                    "percent_complete": round(100.0 * len(completed_chroms) / max(1, total_chroms), 1),
                                    "last_chromosome": chrom,
                                    "parallel_workers": workers,
                                }
                            )
            elif obs_by_chrom:
                targets = {chrom: set(alleles) for chrom, alleles in obs_by_chrom.items()}
                for match_res in avi_source.match_all_chromosomes_streaming(avi_path, targets):
                    chrom = match_res.chrom
                    alleles_for_chrom = obs_by_chrom.pop(chrom)
                    _commit_chromosome(connection, chrom, alleles_for_chrom, match_res.scores)
                    ref_mismatches += match_res.reference_mismatch_alleles
                    unmatched_in_scope += match_res.unmatched_in_scope_alleles
                    completed_chroms.append(chrom)
                connection.commit()

        # Build partial high-PHRED query index once after bulk inserts complete.
        personal_store.ensure_query_indexes(connection)
        score_summary = personal_store.compute_score_summary(connection)
        coverage_audit = _build_coverage_audit(
            audit,
            matched_count=score_summary["matched_count"],
            ref_mismatches=ref_mismatches,
            unmatched_in_scope=unmatched_in_scope,
        )
        final_metadata: JsonObject = {
            **base_metadata,
            "materialization_status": "completed",
            "completed_chromosomes": completed_chroms,
            "coverage_audit": coverage_audit,
            "score_summary": score_summary,
            "materialized_at_utc": utc_now(),
        }
        personal_store.write_metadata(connection, final_metadata)
        connection.commit()

    return _completed_response(
        materialization_state="resumed_and_completed" if resuming else "completed",
        metadata=final_metadata,
        store_file=store_file,
        query_scope=query_scope,
    )


def _commit_chromosome(
    connection: Any,
    chrom: str,
    alleles: dict[tuple[int, str, str], ObservedSnvAllele],
    scores: dict[tuple[int, str, str], avi_source.AviScore],
) -> int:
    chrom_code = personal_store.CHROM_TO_CODE[chrom]
    rows = []
    for key, score in scores.items():
        obs = alleles[key]
        allele_code = personal_store.ALLELE_TO_CODE[(obs.ref, obs.alt)]
        flags = personal_store.encode_flags(is_pass=obs.is_pass, has_conflict=obs.has_conflict)
        rows.append(
            (
                chrom_code,
                obs.pos,
                allele_code,
                score.raw_score,
                score.phred,
                flags,
                obs.depth,
                obs.genotype_quality,
                obs.genotype,
                obs.filter,
                obs.observation_count,
            )
        )
    return personal_store.replace_chromosome_predictions(connection, chrom, rows)


def _build_coverage_audit(
    audit: SnvObservationAudit,
    *,
    matched_count: int | None,
    ref_mismatches: int,
    unmatched_in_scope: int,
) -> JsonObject:
    payload = audit.to_dict()
    if matched_count is not None:
        payload["matched_snv_alleles"] = matched_count
    payload["reference_mismatch_alleles"] = ref_mismatches
    payload["unmatched_in_scope_alleles"] = unmatched_in_scope
    return payload


def _normalize_chromosomes(chromosomes: list[str] | None) -> list[str] | None:
    if chromosomes is None:
        return None
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in chromosomes:
        canonical = canonical_nuclear_chrom(str(raw))
        if canonical is None or canonical not in NUCLEAR_CONTIG_SET:
            raise ValueError(
                f"Chromosome {raw!r} is outside AlphaGenome AVI nuclear scope (chr1-chr22, chrX, chrY)."
            )
        if canonical not in seen:
            seen.add(canonical)
            normalized.append(canonical)
    if not normalized:
        raise ValueError("chromosomes must contain at least one nuclear chromosome when supplied.")
    return normalized


def _is_reusable_completed(
    metadata: JsonObject | None,
    *,
    agi_snapshot_id: str | None,
    agi_origin_snapshot_id: str | None,
    source_fingerprint: str,
    requested_chroms: list[str] | None,
) -> bool:
    if not metadata or metadata.get("materialization_status") != "completed":
        return False
    binding = personal_store.verify_store_binding(
        metadata,
        agi_snapshot_id=agi_snapshot_id,
        agi_origin_snapshot_id=agi_origin_snapshot_id,
    )
    if binding not in {"exact_snapshot_matched", "origin_snapshot_matched"}:
        return False
    if metadata.get("source_fingerprint") != source_fingerprint:
        return False
    prev_scope = metadata.get("scope")
    if requested_chroms is None:
        return prev_scope == "whole_genome"
    if prev_scope == "whole_genome":
        return True
    prev_chroms = set(metadata.get("requested_chromosomes") or [])
    return set(requested_chroms).issubset(prev_chroms)


def _completed_response(
    *,
    materialization_state: str,
    metadata: JsonObject,
    store_file: Path,
    query_scope: JsonObject,
) -> JsonObject:
    score_summary = metadata.get("score_summary") or {}
    coverage_audit = metadata.get("coverage_audit") or {}
    matched_count = int(score_summary.get("matched_count") or 0)
    coverage_state = "data_returned" if matched_count > 0 else "in_scope_empty"
    storage_bytes = store_file.stat().st_size if store_file.is_file() else 0

    next_actions: list[JsonObject] = [
        {
            "action": "query_personal_effect_predictions",
            "operation": QUERY_OPERATION,
            "params": {"model": metadata["model"], "min_phred": 20.0},
        },
        {
            "action": "record_prediction_baseline",
            "operation": "evidence_updates.record_finding_snapshot",
            "params": {"source": metadata["model"]},
        },
    ]

    result: JsonObject = {
        "status": "completed",
        "coverage_state": coverage_state,
        "evidence_kind": "computational_prediction",
        "materialization_state": materialization_state,
        "model": avi_model_declaration(version=metadata.get("library_version")),
        "genome_build": metadata.get("genome_build"),
        "library": metadata.get("library"),
        "library_version": metadata.get("library_version"),
        "agi_snapshot_id": metadata.get("agi_snapshot_id"),
        "scope": metadata.get("scope"),
        "coverage_audit": coverage_audit,
        "score_summary": score_summary,
        "storage_bytes": storage_bytes,
        "materialized_at_utc": metadata.get("materialized_at_utc"),
    }
    envelope_fields: JsonObject = {
        "operation": MATERIALIZE_OPERATION,
        "query_scope": query_scope,
        "personal_context": _env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        "coverage": _env._coverage(
            libraries=[{"library": ALPHAGENOME_AVI_LIBRARY, "state": "complete"}],
            consulted_sources=[ALPHAGENOME_AVI_LIBRARY, "active_genome_index"],
        ),
        "observations": {
            "materialization_state": materialization_state,
            "matched_snv_alleles": matched_count,
            "count_phred_ge_20": int(score_summary.get("count_phred_ge_20") or 0),
            "out_of_scope_non_snv_alleles": int(coverage_audit.get("out_of_scope_non_snv_alleles") or 0),
            "reference_mismatch_alleles": int(coverage_audit.get("reference_mismatch_alleles") or 0),
        },
        "next_actions": next_actions,
    }
    if matched_count > 0:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.SCOPED_ANSWER_ONLY,
            guidance=[COMPUTATIONAL_GUIDANCE, COMPOSITE_MODEL_GUIDANCE, PHRED_RANK_GUIDANCE],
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


def _out_of_scope(*, reason: str, query_scope: JsonObject, observations: JsonObject) -> JsonObject:
    result: JsonObject = {
        "status": "out_of_scope_for_input",
        "coverage_state": "out_of_scope_for_input",
        "reason": reason,
        **observations,
    }
    result["evidence_envelope"] = _env.not_assessed(
        operation=MATERIALIZE_OPERATION,
        reason=reason,
        query_scope=query_scope,
        personal_context=_env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        observations=observations,
        guidance=["out_of_scope_for_input:check_supported_model_and_genome_build"],
    )
    return result
