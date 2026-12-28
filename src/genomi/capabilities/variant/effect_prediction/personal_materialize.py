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
from itertools import islice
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
from . import avi_source, personal_store, prediction_calls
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


def _parallel_matches(avi_path, observations, workers):
    """Bound parent memory to four chromosomes and only publish complete chromosome counts."""
    with ProcessPoolExecutor(max_workers=workers) as pool:
        while batch := dict(islice(observations, 4)):
            pending = {}
            results = {}
            futures = set()
            for chrom, alleles in batch.items():
                shards = _shard_chromosome_alleles(chrom, alleles, enable_sharding=True)
                pending[chrom] = len(shards)
                results[chrom] = avi_source.ChromosomeMatchResult(chrom, {})
                for _, packed, lo, hi in shards:
                    futures.add(pool.submit(_match_tabix_shard_worker, str(avi_path), chrom, packed, lo, hi))
            for future in as_completed(futures):
                futures.remove(future)
                chrom, compact_scores, mismatches, unmatched = future.result()
                result = results[chrom]
                result.reference_mismatch_alleles += mismatches
                result.unmatched_in_scope_alleles += unmatched
                for pos, ref, alt, raw, phred in compact_scores:
                    result.scores[pos, ref, alt] = avi_source.AviScore(chrom, pos, ref, alt, raw, phred)
                pending[chrom] -= 1
                if pending[chrom] == 0:
                    yield batch.pop(chrom), results.pop(chrom)


def _matches(avi_path, observations, *, indexed, workers):
    if not indexed:
        batch = dict(observations)
        targets = {chrom: set(alleles) for chrom, alleles in batch.items()}
        for result in avi_source.match_all_chromosomes_streaming(avi_path, targets):
            yield batch.pop(result.chrom), result
    elif workers == 1:
        for chrom, alleles in observations:
            yield alleles, avi_source.match_chromosome_tabix(avi_path, chrom, set(alleles))
    else:
        yield from _parallel_matches(avi_path, observations, workers)


def materialize_effect_predictions(
    reader: ActiveGenomeIndexReader,
    *,
    agi_work_dir: str | Path,
    model: str = ALPHAGENOME_AVI,
    genome_build: str | None = None,
    chromosomes: list[str] | None = None,
    parallel_workers: int | None = None,
    force: bool = False,
    remove_shared_download: bool = False,
) -> JsonObject:
    """Match an approved AGI's observed SNVs against a local prediction library offline."""
    if model not in SUPPORTED_PERSONAL_MODELS:
        return _out_of_scope(
            reason="unsupported_prediction_model",
            query_scope={"model": model},
            observations={"supported_models": list(SUPPORTED_PERSONAL_MODELS)},
        )

    effective_build = reader.genome_build
    requested_chroms = _normalize_chromosomes(chromosomes)
    if remove_shared_download and requested_chroms:
        raise ValueError("remove_shared_download requires a whole-genome match")
    query_scope: JsonObject = {
        "model": model,
        "genome_build": effective_build,
        "scope": "partial_chromosomes" if requested_chroms is not None else "whole_genome",
        **({"chromosomes": requested_chroms} if requested_chroms is not None else {}),
    }

    if effective_build != "GRCh38" or (genome_build and genome_build != effective_build):
        return _out_of_scope(
            reason="genome_build_outside_model_scope",
            query_scope=query_scope,
            observations={
                "agi_genome_build": effective_build,
                **({"requested_genome_build": genome_build} if genome_build else {}),
                "supported_genome_builds": ["GRCh38"],
            },
        )

    store_file = personal_store.store_path(agi_work_dir, model)
    with library_manager.avi_match_source() as avi_path:
        result = _match_or_reuse(
            reader, avi_path=avi_path, store_file=store_file,
            query_scope=query_scope, requested_chroms=requested_chroms,
            parallel_workers=parallel_workers, force=force,
        )
        if result["status"] != "completed":
            return result
        if avi_path is None:
            result["shared_download"] = {"status": "unavailable"}
        else:
            metadata = personal_store.read_metadata(store_file) or {}
            if remove_shared_download and not personal_store.verified_whole_genome_match(store_file, metadata, result):
                result["shared_download"] = {"status": "retained", "reason": "whole_genome_match_unverified"}
            else:
                result["shared_download"] = library_manager.finish_avi_match(
                    remove=remove_shared_download, fingerprint=metadata.get("source_fingerprint", ""),
                )
        return result


def _match_or_reuse(
    reader: ActiveGenomeIndexReader, *, avi_path: Path | None, store_file: Path,
    query_scope: JsonObject, requested_chroms: list[str] | None, parallel_workers: int | None, force: bool,
) -> JsonObject:
    model = query_scope["model"]
    effective_build = query_scope["genome_build"]
    source_meta = avi_source.avi_source_identity(avi_path) if avi_path else None
    agi_snapshot_id = reader.verified_snapshot_id
    agi_origin_snapshot_id = reader.agi_origin_snapshot_id()
    existing_meta = personal_store.read_metadata(store_file)

    if not force and _is_reusable_completed(
        existing_meta,
        agi_snapshot_id=agi_snapshot_id,
        agi_origin_snapshot_id=agi_origin_snapshot_id,
        source_fingerprint=source_meta["source_fingerprint"] if source_meta else None,
        requested_chroms=requested_chroms,
    ):
        assert existing_meta is not None
        personal_store.compact_if_needed(store_file, expected_count=existing_meta["score_summary"]["matched_count"])
        if not personal_store.current_calls(existing_meta):
            _restore_observations(reader, store_file, existing_meta)
        return _completed_response(
            materialization_state="already_current" if source_meta else "reused_personal_store",
            metadata=existing_meta,
            store_file=store_file,
            query_scope=query_scope,
        )

    if not avi_path or not source_meta:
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

    # A second chromosome request can extend the same snapshot and source.
    # Replay the AGI stream for the combined audit, skipping completed matches.
    extending = (
        not force and existing_meta is not None and personal_store.current_calls(existing_meta)
        and existing_meta.get("materialization_status") == "completed"
        and existing_meta.get("scope") == "partial_chromosomes"
        and existing_meta.get("agi_snapshot_id") == agi_snapshot_id
        and existing_meta.get("source_fingerprint") == source_meta["source_fingerprint"]
    )
    if extending and requested_chroms is not None:
        requested_chroms = list(dict.fromkeys([*existing_meta["requested_chromosomes"], *requested_chroms]))
    resuming = extending or (
        not force
        and existing_meta is not None and personal_store.current_calls(existing_meta)
        and existing_meta.get("materialization_status") == "in_progress"
        and existing_meta.get("agi_snapshot_id") == agi_snapshot_id
        and existing_meta.get("source_fingerprint") == source_meta["source_fingerprint"]
        and (existing_meta.get("requested_chromosomes") == requested_chroms
             or (requested_chroms is not None and set(requested_chroms).issubset(
                 existing_meta.get("requested_chromosomes") or [])))
    )
    if resuming and not extending:
        requested_chroms = existing_meta.get("requested_chromosomes")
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
        "distribution": source_meta["distribution"],
        "genome_build": effective_build,
        "agi_snapshot_id": agi_snapshot_id,
        "agi_artifact_sha256": reader.verified_artifact_sha256,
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

        workers = 1
        if is_tabix:
            if parallel_workers is not None:
                workers = max(1, min(parallel_workers, MAX_PARALLEL_WORKERS))
            elif source_meta["size_bytes"] >= _AUTO_PARALLEL_MIN_FILE_BYTES:
                workers = min(8, os.cpu_count() or 1)
        observations = (
            (chrom, alleles)
            for chrom, alleles in reader.iter_observed_snv_alleles_by_chrom(chromosomes=chrom_filter, audit=audit)
            if chrom not in completed_set
        )
        progress = {"phase": "matching_chromosomes", "model": model, "parallel_workers": workers}
        report_job_progress({**progress, "completed_chromosomes": len(completed_chroms)})
        for alleles, match in _matches(avi_path, observations, indexed=is_tabix, workers=workers):
            _commit_chromosome(connection, match.chrom, alleles, match.scores)
            ref_mismatches += match.reference_mismatch_alleles
            unmatched_in_scope += match.unmatched_in_scope_alleles
            completed_chroms.append(match.chrom)
            personal_store.write_metadata(connection, {
                "completed_chromosomes": completed_chroms,
                "coverage_audit": _build_coverage_audit(
                    audit, matched_count=None, ref_mismatches=ref_mismatches, unmatched_in_scope=unmatched_in_scope,
                ),
            })
            connection.commit()
            report_job_progress({**progress, "completed_chromosomes": len(completed_chroms),
                                 "last_chromosome": match.chrom})
        report_job_progress({**progress, "completed_chromosomes": len(completed_chroms),
                             "total_chromosomes": len(completed_chroms), "percent_complete": 100.0})

        if avi_source.avi_source_identity(avi_path)["source_fingerprint"] != source_meta["source_fingerprint"]:
            raise ValueError("AVI source changed during matching. Rerun against the installed release.")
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


def _restore_observations(reader: ActiveGenomeIndexReader, path: Path, metadata: JsonObject) -> None:
    """Rebuild legacy sample evidence from the bound index without needing the public scores again."""
    if metadata.get("schema_version") != 1:
        raise ValueError("Unknown personal prediction store format.")
    with personal_store.open_writable(path) as db:
        db.execute("begin immediate")
        if personal_store.read_metadata(path) != metadata:
            raise ValueError("Personal predictions changed during refresh.")
        if personal_store.compute_score_summary(db) != metadata["score_summary"]:
            raise ValueError("Incomplete personal prediction store.")
        requested = set(metadata.get("requested_chromosomes") or ()) or None
        audit = SnvObservationAudit()
        restored = 0
        for chrom, alleles in reader.iter_observed_snv_alleles_by_chrom(chromosomes=requested, audit=audit):
            scores = {}
            for row in db.execute(
                "select pos, allele_code, raw_score, phred from allele_predictions where chrom_code = ?",
                (personal_store.CHROM_TO_CODE[chrom],),
            ):
                pos, code, raw, phred = row
                ref, alt = personal_store.CODE_TO_ALLELE[code]
                if (pos, ref, alt) not in alleles:
                    raise ValueError("A matched allele could not be recovered from this genome.")
                scores[pos, ref, alt] = avi_source.AviScore(chrom, pos, ref, alt, raw, phred)
            restored += _commit_chromosome(db, chrom, alleles, scores)
            report_job_progress({"phase": "restoring_observations", "last_chromosome": chrom})
        if restored != metadata["score_summary"]["matched_count"]:
            raise ValueError("Personal predictions could not be rebound to this genome.")
        refreshed = {
            "schema_version": personal_store.STORE_SCHEMA_VERSION,
            "score_summary": personal_store.compute_score_summary(db),
            "coverage_audit": {**metadata["coverage_audit"], **audit.to_dict()},
        }
        personal_store.write_metadata(db, refreshed)
    metadata.update(refreshed)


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
        if obs.additional:
            primary, repeats = prediction_calls.repeated_calls(obs)
            passing = primary["is_pass"]
            depth, quality = primary["depth"], primary["genotype_quality"]
            genotype = primary["genotype"]
            site_filter, sample_filter = primary["filter"], primary["genotype_filter"]
        else:
            passing, depth, quality = obs.is_pass, obs.depth, obs.genotype_quality
            genotype, site_filter, sample_filter = obs.genotype, obs.filter, obs.genotype_filter
            repeats = None
        flags = personal_store.encode_flags(is_pass=passing, has_conflict=obs.has_conflict)
        rows.append(
            (
                chrom_code,
                obs.pos,
                allele_code,
                score.raw_score,
                score.phred,
                flags,
                depth,
                quality,
                genotype,
                site_filter,
                obs.observation_count,
                sample_filter,
                repeats,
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
    source_fingerprint: str | None,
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
    if not metadata.get("source_fingerprint") or metadata.get("model") != ALPHAGENOME_AVI:
        return False
    if metadata.get("genome_build") != "GRCh38" or metadata.get("library") != ALPHAGENOME_AVI_LIBRARY:
        return False
    if not isinstance((metadata.get("score_summary") or {}).get("matched_count"), int):
        return False
    if source_fingerprint and metadata["source_fingerprint"] != source_fingerprint:
        return False
    prev_scope = metadata.get("scope")
    if requested_chroms is None:
        return prev_scope == "whole_genome"
    if prev_scope == "whole_genome":
        return True
    prev_chroms = set(metadata.get("requested_chromosomes") or [])
    return prev_scope == "partial_chromosomes" and set(requested_chroms).issubset(prev_chroms)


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
        "distribution": metadata.get("distribution"),
        "agi_snapshot_id": metadata.get("agi_snapshot_id"),
        "scope": metadata.get("scope"),
        **({"matched_chromosomes": metadata["requested_chromosomes"]} if metadata.get("requested_chromosomes") else {}),
        "coverage_audit": coverage_audit,
        "score_summary": score_summary,
        "storage_bytes": storage_bytes,
        "materialized_at_utc": metadata.get("materialized_at_utc"),
    }
    stored_only = materialization_state == "reused_personal_store"
    envelope_fields: JsonObject = {
        "operation": MATERIALIZE_OPERATION,
        "query_scope": query_scope,
        "personal_context": _env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        "coverage": _env._coverage(
            libraries=[] if stored_only else [{"library": ALPHAGENOME_AVI_LIBRARY, "state": "complete"}],
            consulted_sources=["personal_alphagenome_avi_store" if stored_only else ALPHAGENOME_AVI_LIBRARY,
                               "active_genome_index"],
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
