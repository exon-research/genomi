from __future__ import annotations

from .vcf import VcfHeader
from .vcf import iter_sample_records
from .vcf import parse_record_fields
from .vcf import read_header
from .vcf import sample_count_from_parts
from collections.abc import Callable
from pathlib import Path
from typing import Any, TYPE_CHECKING
import contextlib
import json
import os
import sqlite3
from ._agi_readiness import (
    _active_genome_index_readiness_from_connection,
    ensure_active_genome_index_complete,
    guard_agi_rebuild,
)
from ._agi_schema import _ROW_FILTER, ActiveGenomeIndexStats, SCHEMA_VERSION, _ReferenceRunCoalescer, _ROW_RECORD_KIND, _ROW_IS_VARIANT, _active_genome_index_build_lock, _byte_ranges, _create_query_indexes, _insert_metadata, _insert_record_batch, _insert_stat_rows, _merge_records, _is_plain_vcf, _mark_active_genome_index_build_completed, _mark_active_genome_index_variants_ready, _multiprocessing_context, _record_row, _reset_schema, _shard_path, _upsert_metadata, connect, connect_existing, default_agi_path
from .identity import agi_snapshot_identity_from_metadata, mint_agi_snapshot_identity, source_content_sha256 as _source_content_sha256
from .record_kinds import RECORD_KIND_NO_CALL
from ._agi_schema import _build_connection
from .revisions import require_mutable_agi_build_path
from ..runtime.sqlite_support import enable_wal


if TYPE_CHECKING:
    from .source_intake.vcf_stream import VcfStream


def create_active_genome_index(
    vcf_path: str | Path,
    agi_path: str | Path | None = None,
    *,
    include_reference: bool = True,
    commit_every: int = 50_000,
    max_records: int | None = None,
    parallel_workers: int | None = None,
    progress_every: int | None = None,
    progress: Callable[[int, int], None] | None = None,
    reuse_existing: bool = True,
    defer_reference: bool = False,
    source_format: str | None = None,
    provider: str | None = None,
    genome_build: str = "auto",
    source_content_sha256: str | None = None,
    stream: VcfStream | None = None,
) -> dict[str, Any]:
    vcf_path = Path(vcf_path)
    effective_source_content_sha256 = source_content_sha256 or _source_content_sha256(vcf_path)
    agi_path = require_mutable_agi_build_path(
        Path(agi_path) if agi_path is not None else default_agi_path(vcf_path)
    )
    agi_path.parent.mkdir(parents=True, exist_ok=True)
    _guard_agi_rebuild(agi_path)
    effective_source_format = source_format or ("gvcf" if include_reference else "vcf")
    # Only private work names may be reclaimed. Compare names without
    # following links, since a native BGZF keeps its bytes at the input.
    from .canonical import build_canonical_bgzip, canonical_paths_for_active_genome_index, canonical_vcf_path

    per_active_genome_index_canonical, per_active_genome_index_gzi = canonical_paths_for_active_genome_index(agi_path)
    owned_canonicals = {
        canonical_vcf_path(agi_path.parent).absolute(),
        per_active_genome_index_canonical.absolute(),
    }
    already_canonical = Path(str(vcf_path) + ".gzi").exists() and vcf_path.absolute() in owned_canonicals
    if stream and defer_reference:
        raise ValueError("reference_pass_requires_seekable_input")
    if not stream and not already_canonical:
        # Per-Active-Genome-Index canonical so two Active Genome Index files that share a parent dir
        # (e.g. test_genotype_support_classifies_supported_and_weak_calls)
        # keep their own bgzip canonicals instead of stomping each other.
        build_canonical_bgzip(
            vcf_path,
            agi_path.parent,
            force=not reuse_existing,
            canonical_path=per_active_genome_index_canonical,
            gzi_path=per_active_genome_index_gzi,
        )
        vcf_path = per_active_genome_index_canonical
    if reuse_existing:
        cached = _cached_active_genome_index_if_usable(
            vcf_path,
            agi_path,
            include_reference=include_reference,
            max_records=max_records,
            source_format=effective_source_format,
            provider=provider,
            genome_build=genome_build,
            source_content_sha256=effective_source_content_sha256,
        )
        if cached is not None:
            return cached
    # Serialize concurrent builders on the same Active Genome Index path. Without this,
    # parallel callers (e.g. 10 agent sessions all calling
    # genomi.parse_source on the same VCF) race on the SQLite
    # writer and most fail with "database is locked". After acquiring the
    # advisory lock, re-check for a now-complete cached Active Genome Index in case
    # another process just finished — that converts the slow path into the
    # fast path for every follower.
    with _active_genome_index_build_lock(agi_path):
        _guard_agi_rebuild(agi_path)
        if reuse_existing:
            cached = _cached_active_genome_index_if_usable(
                vcf_path,
                agi_path,
                include_reference=include_reference,
                max_records=max_records,
                source_format=effective_source_format,
                provider=provider,
                genome_build=genome_build,
                source_content_sha256=effective_source_content_sha256,
            )
            if cached is not None:
                return cached
        header = stream.header if stream else read_header(vcf_path)
        workers = (stream.workers(vcf_path, parallel_workers, max_records) if stream else
                   _resolved_parallel_workers(vcf_path, parallel_workers=parallel_workers, max_records=max_records))
        if workers > 1 and not stream:
            return _create_active_genome_index_parallel(
                vcf_path,
                agi_path,
                header=header,
                include_reference=include_reference,
                commit_every=commit_every,
                workers=workers,
                max_records=max_records,
                defer_reference=defer_reference,
                source_format=effective_source_format,
                provider=provider,
                genome_build=genome_build,
                source_content_sha256=effective_source_content_sha256,
            )
        # Phase A defers the reference tail exactly like the parallel path: store
        # only variants now (mark variants_ready), let append_reference_pass fill
        # in the reference rows later. Stats still count every record — _populate_records
        # tallies reference rows before skipping their storage — so they are final
        # after this pass. A defer only makes sense when there is a reference tail
        # to defer (include_reference); otherwise it is a complete variant-only index.
        defer_now = defer_reference and include_reference
        agi_path.unlink(missing_ok=True)
        with _build_connection(agi_path) as connection:
            _reset_schema(connection)
            snapshot_identity = _insert_metadata(
                connection,
                vcf_path,
                header,
                include_reference,
                max_records=max_records,
                source_format=effective_source_format,
                provider=provider,
                genome_build=genome_build,
                source_content_sha256=effective_source_content_sha256,
                streamed=stream is not None,
            )
            stats = _populate_records(
                connection,
                vcf_path,
                include_reference=include_reference and not defer_now,
                commit_every=commit_every,
                max_records=max_records,
                progress_every=progress_every,
                progress=progress,
                stream=stream, workers=workers,
            )
            _create_query_indexes(connection)
            _insert_stat_rows(connection, stats)
            defer_now = defer_now and _has_reference_tail(stats)
            if defer_now:
                _mark_active_genome_index_variants_ready(connection)
            else:
                _mark_active_genome_index_build_completed(connection)
            connection.commit()
            enable_wal(connection)
            return {
                **snapshot_identity,
                "status": "variants_ready" if defer_now else "completed",
                "active_genome_index_complete": not defer_now,
                "variants_ready": True,
                "reference_pending": defer_now,
                **({} if stream else {"vcf_path": str(vcf_path)}),
                "agi_path": str(agi_path),
                "schema_version": SCHEMA_VERSION,
                "include_reference": include_reference,
                "parallel_workers": workers,
                "stats": stats.to_dict(),
                "header": header.to_dict(),
            }


def _has_reference_tail(stats: ActiveGenomeIndexStats) -> bool:
    """Whether the variants pass left non-variant rows for the reference pass.

    A source whose every record is a variant is complete after the variants
    pass; deferring would start a reference job with nothing to append.
    """

    return stats.variant_records < stats.total_records


def _guard_agi_rebuild(agi_path: Path) -> None:
    if agi_path.exists():
        with connect_existing(agi_path) as connection:
            guard_agi_rebuild(connection)


def _cached_active_genome_index_if_usable(
    vcf_path: Path,
    agi_path: Path,
    *,
    include_reference: bool,
    max_records: int | None,
    source_format: str | None,
    provider: str | None = None,
    genome_build: str = "auto",
    source_content_sha256: str | None = None,
) -> dict[str, Any] | None:
    if not agi_path.exists():
        return None
    try:
        with connect_existing(agi_path) as connection:
            readiness = _active_genome_index_readiness_from_connection(connection)
            metadata = readiness["metadata"]
            stats = readiness["stats"]
    except (sqlite3.Error, json.JSONDecodeError, ValueError):
        return None
    stat = vcf_path.stat()
    if not readiness["complete"]:
        return None
    # Streamed intakes have no retained seekable source. Only their exact
    # digest can permit reusing the same complete AGI after a rename.
    if metadata.get("vcf_path") != str(vcf_path) and (metadata.get("vcf_path") or not source_content_sha256):
        return None
    if source_format is not None and metadata.get("source_format") != source_format:
        return None
    if provider is not None and metadata.get("provider") != provider:
        return None
    if metadata.get("genome_build") != genome_build:
        return None
    if source_content_sha256 is not None and metadata.get("source_content_sha256") != source_content_sha256:
        return None
    if int(metadata.get("vcf_size_bytes") or -1) != stat.st_size:
        return None
    if bool(metadata.get("include_reference")) != include_reference:
        return None
    if not _cached_record_limit_satisfies_request(metadata.get("max_records"), max_records):
        return None
    if not stats:
        return None
    return {
        **agi_snapshot_identity_from_metadata(metadata),
        "status": "cached",
        "active_genome_index_complete": True,
        **({"vcf_path": str(vcf_path)} if metadata.get("vcf_path") else {}),
        "agi_path": str(agi_path),
        "schema_version": SCHEMA_VERSION,
        "include_reference": include_reference,
        "parallel_workers": 0,
        "stats": stats,
        "header": metadata.get("header") or {},
    }

def _cached_record_limit_satisfies_request(cached_max_records: Any, requested_max_records: int | None) -> bool:
    if cached_max_records is None:
        return True
    if requested_max_records is None:
        return False
    try:
        return int(cached_max_records) >= int(requested_max_records)
    except (TypeError, ValueError):
        return False

def _create_active_genome_index_parallel(
    vcf_path: Path,
    agi_path: Path,
    *,
    header: VcfHeader,
    include_reference: bool,
    commit_every: int,
    workers: int,
    max_records: int | None,
    defer_reference: bool = False,
    source_format: str = "vcf",
    provider: str | None = None,
    genome_build: str = "auto",
    source_content_sha256: str,
) -> dict[str, Any]:
    # `mode` drives which rows each shard stores:
    # - include_reference=False  → "variants" forever (a complete variant-only
    #   index; there is no reference tail to defer).
    # - defer_reference          → "variants" now (Phase A → variants_ready),
    #   reference appended later by append_reference_pass (Phase B).
    # - otherwise                → "all" (single-phase complete build).
    # Phase A still counts every record, so stats are final after this pass —
    # Phase B only fills in the stored reference rows.
    if not include_reference:
        defer_reference = False
        mode = "variants"
    elif defer_reference:
        mode = "variants"
    else:
        mode = "all"
    agi_path.unlink(missing_ok=True)
    connection = connect(agi_path)
    shard_paths: list[Path] = []
    try:
        _reset_schema(connection)
        snapshot_identity = _insert_metadata(
            connection,
            vcf_path,
            header,
            include_reference,
            max_records=max_records,
            source_format=source_format,
            provider=provider,
            genome_build=genome_build,
            source_content_sha256=source_content_sha256,
        )
        ranges, shard_worker = _shard_ranges_and_worker(vcf_path, workers)
        shard_paths = [_shard_path(agi_path, shard_index) for shard_index in range(len(ranges))]
        for shard_path in shard_paths:
            if shard_path.exists():
                shard_path.unlink()
        tasks = [
            (
                str(vcf_path),
                str(shard_paths[index]),
                start,
                end,
                header.samples,
                mode,
                commit_every,
            )
            for index, (start, end) in enumerate(ranges)
        ]
        context = _multiprocessing_context()
        with context.Pool(processes=len(tasks)) as pool:
            shard_results = pool.map(shard_worker, tasks)

        stats = _merge_active_genome_index_shards(connection, shard_results)
        _create_query_indexes(connection)
        _insert_stat_rows(connection, stats)
        defer_reference = defer_reference and _has_reference_tail(stats)
        if defer_reference:
            _mark_active_genome_index_variants_ready(connection)
        else:
            _mark_active_genome_index_build_completed(connection)
        connection.commit()
        enable_wal(connection)
        return {
            **snapshot_identity,
            "status": "variants_ready" if defer_reference else "completed",
            "active_genome_index_complete": not defer_reference,
            "variants_ready": True,
            "reference_pending": defer_reference,
            "vcf_path": str(vcf_path),
            "agi_path": str(agi_path),
            "schema_version": SCHEMA_VERSION,
            "include_reference": include_reference,
            "parallel_workers": len(tasks),
            "stats": stats.to_dict(),
            "header": header.to_dict(),
        }
    finally:
        connection.close()
        for shard_path in shard_paths:
            with contextlib.suppress(FileNotFoundError):
                shard_path.unlink()

def _shard_ranges_and_worker(vcf_path: Path, workers: int) -> tuple[list[tuple[int, int]], Callable[[Any], dict[str, Any]]]:
    """Partition the canonical for parallel parsing.

    A bgzip canonical with a `.gzi` is partitioned by BGZF block (the real
    parse path, since parse_source always canonicalizes to bgzip). A plain
    uncompressed VCF is partitioned by raw byte range.
    """
    if _bgzip_indexed(vcf_path):
        from .parallel_build import bgzf_block_ranges, build_shard_from_bgzf_range

        return bgzf_block_ranges(str(vcf_path) + ".gzi", workers), build_shard_from_bgzf_range
    return _byte_ranges(vcf_path.stat().st_size, workers), _build_active_genome_index_shard

def append_reference_pass(
    agi_path: str | Path,
    vcf_path: str | Path | None = None,
    *,
    commit_every: int = 50_000,
    parallel_workers: int | None = None,
) -> dict[str, Any]:
    """Phase B: append the reference-block tail to a variants_ready index.

    Parses only non-variant records (in parallel, coalescing reference runs)
    into shard DBs, merges them into the existing index, and flips it to
    completed. Stats are left untouched — Phase A already counted every
    record. Idempotent: a no-op on an index that is already complete.

    When vcf_path is omitted it is resolved from the index's own
    metadata.vcf_path (the per-index canonical bgzip that survives parse for
    exactly this kind of follow-up read).
    """
    agi_path = require_mutable_agi_build_path(agi_path)
    readiness = _active_genome_index_readiness_from_path(agi_path)
    if readiness.get("complete"):
        return {
            "status": "completed",
            "active_genome_index_complete": True,
            "agi_path": str(agi_path),
            "reference_pending": False,
            "note": "Reference pass already complete; nothing to do.",
        }
    # When the caller passes an explicit vcf_path it owns that file's lifecycle;
    # only a canonical we resolved ourselves (the index's own metadata.vcf_path)
    # is ours to reclaim once the reference tail lands.
    owns_canonical = vcf_path is None
    vcf_path = Path(vcf_path) if vcf_path is not None else _canonical_source_for_index(agi_path)
    if owns_canonical:
        from .canonical import canonical_paths_for_active_genome_index, canonical_vcf_path
        if vcf_path.absolute() not in {
            canonical_vcf_path(agi_path.parent).absolute(),
            canonical_paths_for_active_genome_index(agi_path)[0].absolute(),
        }:
            raise ValueError("invalid_reference_work_path")
    workers = _resolved_parallel_workers(vcf_path, parallel_workers=parallel_workers, max_records=None)
    with _active_genome_index_build_lock(agi_path):
        ensure_active_genome_index_complete(agi_path)
        readiness = _active_genome_index_readiness_from_path(agi_path)
        if readiness.get("complete"):
            return {
                "status": "completed",
                "active_genome_index_complete": True,
                "agi_path": str(agi_path),
                "reference_pending": False,
            }
        expected = readiness["metadata"].get("source_content_sha256") if vcf_path.is_symlink() else None
        if expected and _source_content_sha256(vcf_path) != expected:
            raise ValueError("reference_input_changed")
        connection = connect_existing(agi_path)
        shard_paths: list[Path] = []
        try:
            ranges, shard_worker = _shard_ranges_and_worker(vcf_path, workers)
            # Offset shard indices well past any Phase A shard names so a Phase A
            # shard left behind by a crash can never be mistaken for a Phase B one.
            shard_paths = [_shard_path(agi_path, 1000 + shard_index) for shard_index in range(len(ranges))]
            for shard_path in shard_paths:
                shard_path.unlink(missing_ok=True)
            header_samples = _header_samples_from_index(connection)
            tasks = [
                (str(vcf_path), str(shard_paths[index]), start, end, header_samples, "reference", commit_every)
                for index, (start, end) in enumerate(ranges)
            ]
            context = _multiprocessing_context()
            with context.Pool(processes=len(tasks)) as pool:
                shard_results = pool.map(shard_worker, tasks)
            if expected and _source_content_sha256(vcf_path) != expected:
                raise ValueError("reference_input_changed")
            _merge_active_genome_index_shards(connection, shard_results)
            _rotate_agi_snapshot_identity(connection)
            _mark_active_genome_index_build_completed(connection)
            connection.commit()
        finally:
            connection.close()
            for shard_path in shard_paths:
                with contextlib.suppress(FileNotFoundError):
                    shard_path.unlink()
    # The index is now complete and reads only its own SQLite — capability tools
    # never reopen the canonical. Phase B was its sole remaining reader, so the
    # canonical bgzip (and its .gzi) can be reclaimed now. This is the correctly
    # timed disk reclaim that parse_source used to do too early (orphaning the
    # very file this pass needs).
    if owns_canonical:
        for stale in (vcf_path, Path(str(vcf_path) + ".gzi")):
            with contextlib.suppress(OSError):
                stale.unlink()
    return {
        "status": "completed",
        "active_genome_index_complete": True,
        "reference_pending": False,
        "agi_path": str(agi_path),
        "vcf_path": str(vcf_path),
        "parallel_workers": len(tasks),
    }


def _rotate_agi_snapshot_identity(connection: sqlite3.Connection) -> None:
    """Give the completed reference pass its own immutable revision identity."""

    metadata = {
        str(row["key"]): json.loads(row["value"])
        for row in connection.execute(
            "select key, value from metadata where key in ('source_content_sha256', 'genome_build', 'schema_version')"
        )
    }
    identity = mint_agi_snapshot_identity(
        source_content_sha256=str(metadata["source_content_sha256"]),
        genome_build=str(metadata.get("genome_build") or "auto"),
        schema_version=int(metadata["schema_version"]),
    )
    for key, value in identity.items():
        _upsert_metadata(connection, key, value)

def _active_genome_index_readiness_from_path(agi_path: Path) -> dict[str, Any]:
    if not agi_path.exists():
        return {"complete": False, "variants_ready": False}
    try:
        with connect_existing(agi_path) as connection:
            return _active_genome_index_readiness_from_connection(connection)
    except (sqlite3.Error, json.JSONDecodeError, ValueError):
        return {"complete": False, "variants_ready": False}

def _header_samples_from_index(connection: sqlite3.Connection) -> list[str]:
    from ._agi_schema import read_header_from_active_genome_index

    return read_header_from_active_genome_index(connection).samples

def _canonical_source_for_index(agi_path: Path) -> Path:
    from ._agi_readiness import canonical_source_for_active_genome_index

    with connect_existing(agi_path) as connection:
        return canonical_source_for_active_genome_index(connection)

def _build_active_genome_index_shard(args: tuple[str, str, int, int, list[str], str, int]) -> dict[str, Any]:
    vcf_path_raw, shard_path_raw, start, end, sample_names, mode, commit_every = args
    vcf_path = Path(vcf_path_raw)
    shard_path = Path(shard_path_raw)
    connection = connect(shard_path)
    try:
        _reset_schema(connection)
        stats = _populate_records_from_byte_range(
            connection,
            vcf_path,
            start=start,
            end=end,
            sample_names=sample_names,
            mode=mode,
            commit_every=commit_every,
        )
        connection.commit()
        return {"shard_path": str(shard_path), "stats": stats.to_dict()}
    finally:
        connection.close()

def _populate_records_from_byte_range(
    connection: sqlite3.Connection,
    vcf_path: Path,
    *,
    start: int,
    end: int,
    sample_names: list[str],
    mode: str,
    commit_every: int,
) -> ActiveGenomeIndexStats:
    from .vcf import alt_is_reference_only

    store_variants = mode in ("all", "variants")
    store_reference = mode in ("all", "reference")
    count_stats = mode != "reference"
    total = 0
    variant = 0
    reference = 0
    no_call = 0
    pass_count = 0
    fail_count = 0
    batch: list[tuple[Any, ...]] = []

    with vcf_path.open("rb") as handle:
        if start > 0:
            handle.seek(start - 1)
            previous = handle.read(1)
            if previous != b"\n":
                handle.readline()
        else:
            handle.seek(start)
        while True:
            offset = handle.tell()
            if offset >= end:
                break
            raw = handle.readline()
            if not raw:
                break
            if raw.startswith(b"#"):
                continue
            text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not text:
                continue
            parts = text.split("\t")
            sample_count = sample_count_from_parts(parts, sample_names)
            reference_only = alt_is_reference_only(parts[4]) if len(parts) > 4 else True
            if reference_only and not (store_reference or count_stats):
                continue
            for sample_index in range(sample_count):
                if count_stats:
                    total += 1
                record = parse_record_fields(
                    parts,
                    sample_names=sample_names,
                    sample_index=sample_index,
                    offset=offset,
                    line_length=len(raw),
                )
                row = _record_row(record)
                is_variant = bool(row[_ROW_IS_VARIANT])
                is_no_call = row[_ROW_RECORD_KIND] == RECORD_KIND_NO_CALL
                if count_stats:
                    if is_variant:
                        variant += 1
                    elif is_no_call:
                        no_call += 1
                    else:
                        reference += 1
                    if record.filter == "PASS":
                        pass_count += 1
                    elif record.filter == "FAIL":
                        fail_count += 1
                if is_variant:
                    if not store_variants:
                        continue
                elif not store_reference:
                    continue
                batch.append(row)
                if len(batch) >= commit_every:
                    _insert_record_batch(connection, batch)
                    connection.commit()
                    batch.clear()

    if batch:
        _insert_record_batch(connection, batch)
    return ActiveGenomeIndexStats(
        total_records=total,
        variant_records=variant,
        reference_records=reference,
        no_call_records=no_call,
        pass_records=pass_count,
        fail_records=fail_count,
    )

def _merge_active_genome_index_shards(connection: sqlite3.Connection, shard_results: list[dict[str, Any]]) -> ActiveGenomeIndexStats:
    total = variant = reference = no_call = pass_count = fail_count = 0
    for index, result in enumerate(shard_results):
        stats = result.get("stats") or {}
        total += int(stats.get("total_records") or 0)
        variant += int(stats.get("variant_records") or 0)
        reference += int(stats.get("reference_records") or 0)
        no_call += int(stats.get("no_call_records") or 0)
        pass_count += int(stats.get("pass_records") or 0)
        fail_count += int(stats.get("fail_records") or 0)
        alias = f"shard_{index}"
        connection.execute(f"attach database ? as {alias}", (str(result["shard_path"]),))
        try:
            _merge_records(connection, alias)
            connection.commit()
        finally:
            connection.execute(f"detach database {alias}")
    return ActiveGenomeIndexStats(
        total_records=total,
        variant_records=variant,
        reference_records=reference,
        no_call_records=no_call,
        pass_records=pass_count,
        fail_records=fail_count,
    )

def _resolved_parallel_workers(vcf_path: Path, *, parallel_workers: int | None, max_records: int | None) -> int:
    if max_records is not None:
        return 1
    # A bgzip file with a `.gzi` block index can be partitioned by block and
    # parsed in parallel. A plain (uncompressed) VCF can be partitioned by raw
    # byte range. Plain gzip without a `.gzi` cannot be seeked into, so it
    # stays single-threaded.
    plain = _is_plain_vcf(vcf_path)
    bgzip_indexed = (not plain) and Path(str(vcf_path) + ".gzi").exists()
    if not (plain or bgzip_indexed):
        return 1
    if parallel_workers is not None:
        return max(1, int(parallel_workers))
    size = vcf_path.stat().st_size
    # bgzip is ~4-5x denser than plain VCF, so use a smaller byte threshold for
    # the compressed case to still parallelize genome-scale gVCFs.
    threshold = 128 * 1024 * 1024 if bgzip_indexed else 512 * 1024 * 1024
    if size < threshold:
        return 1
    # Scale to the host: the per-record parse is CPU-bound and embarrassingly
    # parallel, so use every core but one (left for the OS and the coordinator
    # that merges shards). Still bounded by file size so a just-over-threshold
    # input does not spawn more workers than there is work to split.
    requested = max(1, (os.cpu_count() or 1) - 1)
    return min(requested, max(1, size // (16 * 1024 * 1024)))

def _bgzip_indexed(vcf_path: Path) -> bool:
    return (not _is_plain_vcf(vcf_path)) and Path(str(vcf_path) + ".gzi").exists()

def _populate_records(
    connection: sqlite3.Connection,
    vcf_path: Path,
    *,
    include_reference: bool,
    commit_every: int,
    max_records: int | None,
    progress_every: int | None,
    progress: Callable[[int, int], None] | None,
    stream: VcfStream | None = None,
    workers: int = 1,
) -> ActiveGenomeIndexStats:
    total = 0
    variant = 0
    reference = 0
    no_call = 0
    pass_count = 0
    fail_count = 0
    batch: list[tuple[Any, ...]] = []
    coalescer = _ReferenceRunCoalescer()

    def _emit(row: tuple[Any, ...]) -> None:
        batch.append(row)
        if len(batch) >= commit_every:
            _insert_record_batch(connection, batch)
            connection.commit()
            batch.clear()

    rows = (stream.rows(workers, max_records) if stream else
            (_record_row(record) for record in iter_sample_records(vcf_path, limit=max_records)))
    with contextlib.closing(rows):
        for row in rows:
            total += 1
            is_variant = bool(row[_ROW_IS_VARIANT])
            is_no_call = row[_ROW_RECORD_KIND] == RECORD_KIND_NO_CALL
            if is_variant:
                variant += 1
            elif is_no_call:
                no_call += 1
            else:
                reference += 1
            if row[_ROW_FILTER] == "PASS":
                pass_count += 1
            elif row[_ROW_FILTER] == "FAIL":
                fail_count += 1
            if not include_reference and not is_variant:
                continue
            # Coalesce contiguous reference blocks with the same FILTER, DP and GQ
            # into a single stored row. Fine-grained gVCFs emit short (sometimes
            # near-per-base) reference blocks; storing each as its own row is what
            # blows the index up to tens of GB. A merged row spans pos..end exactly
            # like the large reference blocks gVCFs already produce, so every
            # downstream reader treats it identically — no schema or reader change.
            if is_variant or is_no_call:
                for flushed in coalescer.flush():
                    _emit(flushed)
                _emit(row)
            else:
                for flushed in coalescer.add(row):
                    _emit(flushed)
            if progress is not None and progress_every is not None and total % progress_every == 0:
                progress(total, variant)

    for flushed in coalescer.flush():
        _emit(flushed)
    if batch:
        _insert_record_batch(connection, batch)

    return ActiveGenomeIndexStats(
        total_records=total,
        variant_records=variant,
        reference_records=reference,
        no_call_records=no_call,
        pass_records=pass_count,
        fail_records=fail_count,
    )
