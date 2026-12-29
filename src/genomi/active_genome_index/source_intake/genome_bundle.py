from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

from ...runtime.liftover import normalize_build
from ...runtime.paths import (
    ACTIVE_GENOME_INDEX_DB_NAME,
    run_evidence_db_path_for_source,
    run_evidence_dir_for_source,
    run_output_path_for_source,
    run_project_dir_for_source,
    run_reference_dir_for_source,
    run_work_dir_for_source,
    sample_slug_from_source,
    shared_evidence_db_path,
)
from .._agi_schema import (
    SCHEMA_VERSION,
    _ROW_FILTER,
    _ROW_RECORD_KIND,
    _build_connection,
    _create_query_indexes,
    _insert_record_batch,
    _insert_source_header_lines,
    read_header_from_active_genome_index,
)
from ..active_genome_index import _chrom_sort
from ..import_space import check_workspace
from ..observations import normalize_allele, normalize_alt, vcf_call
from ..record_kinds import (
    RECORD_KIND_NO_CALL,
    RECORD_KIND_REFERENCE_BLOCK,
    RECORD_KIND_VARIANT_CALL,
)
from ..revisions import require_mutable_agi_build_path
from ..site_filter_counts import site_filter_bucket, site_filter_counts
from ..vcf_info import format_vcf_info
from .agi_store import (
    JsonObject,
    _cached_array_active_genome_index_if_usable,
    _init_source_evidence_db,
    _insert_source_active_genome_index_metadata,
    _insert_source_stat_rows,
    _mark_source_active_genome_index_completed,
    _reset_source_active_genome_index_schema,
)
from .bundle_files import BundleFiles
from .detection import SourceDetection, detect_source

UNVERIFIED_GENOME_CALL = "UnverifiedGenomeCall"


def parse_genome_bundle_source(
    source: str | Path,
    *,
    managed: bool = False,
    detection: SourceDetection | None = None,
    evidence_db: str | Path | None = None,
    source_evidence_db: str | Path | None = None,
    shared_evidence_db: str | Path | None = None,
    genome_build: str = "auto",
    force: bool = False,
    max_records: int | None = None,
) -> JsonObject:
    source_path = Path(source)
    detection = detection or detect_source(source_path)
    if detection.source_format != "genome":
        raise ValueError(f"no .genome bundle parser for source_format: {detection.source_format}")
    project_dir = run_project_dir_for_source(source_path, source_format="genome")
    work_dir = run_work_dir_for_source(source_path, source_format="genome")
    evidence_dir = run_evidence_dir_for_source(source_path, source_format="genome")
    reference_dir = run_reference_dir_for_source(source_path, source_format="genome")
    db_path = (
        Path(evidence_db)
        if evidence_db is not None
        else run_evidence_db_path_for_source(source_path, source_format="genome")
    )
    shared_db = Path(shared_evidence_db) if shared_evidence_db is not None else shared_evidence_db_path()
    agi_path = run_output_path_for_source(source_path, ACTIVE_GENOME_INDEX_DB_NAME, source_format="genome")
    project_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    reference_dir.mkdir(parents=True, exist_ok=True)

    bundle = BundleFiles(source_path, detection.member_name)
    manifest = _read_manifest(bundle)
    effective_build = _effective_genome_build(genome_build, manifest.get("genome_build"), detection.reference_build)

    _init_source_evidence_db(
        db_path,
        source_path,
        source_format="genome",
        source_evidence_db=source_evidence_db,
        shared_evidence_db=shared_db,
    )
    from .published import cached_single_build
    cache = cached_single_build(
        source_path, detection, work_dir, build=effective_build, limit=max_records, force=force,
    ) if managed else None
    agi_result = cache or _build_genome_bundle_active_genome_index(
        source_path,
        bundle,
        agi_path,
        detection=detection,
        genome_build=effective_build,
        manifest=manifest,
        force=force,
        max_records=max_records,
    )
    return {
        "workflow_area": "active-genome-index",
        "status": "completed",
        "source": str(source_path),
        "source_format": "genome",
        "source_kind": "genome_bundle",
        "source_member": detection.member_name,
        "provider": detection.provider,
        "sample_slug": sample_slug_from_source(source_path, source_format="genome"),
        "genome_build": effective_build,
        "evidence_db": str(db_path),
        "shared_evidence_db": str(shared_db),
        "project_dir": str(project_dir),
        "work_dir": str(work_dir),
        "evidence_dir": str(evidence_dir),
        "reference_dir": str(reference_dir),
        "outputs": {"agi_path": agi_result["agi_path"], **({"bundle_dir": str(source_path)} if not managed and source_path.is_dir() else {})},
        "steps": [
            {
                "name": "build-active-genome-index",
                "result": agi_result,
                "reason": "The .genome bundle variants are digitized into an Active Genome Index.",
            }
        ],
    }


def _build_genome_bundle_active_genome_index(
    source_path: Path,
    bundle: BundleFiles,
    agi_path: Path,
    *,
    detection: SourceDetection,
    genome_build: str,
    manifest: JsonObject,
    force: bool,
    max_records: int | None,
) -> JsonObject:
    agi_path = require_mutable_agi_build_path(agi_path)
    if agi_path.exists() and not force:
        cached = _cached_array_active_genome_index_if_usable(
            source_path,
            agi_path,
            detection=detection,
            source_format="genome",
            genome_build=genome_build,
            max_records=max_records,
        )
        if cached is not None:
            return cached
    agi_path.parent.mkdir(parents=True, exist_ok=True)
    with _build_connection(agi_path) as connection:
        _reset_source_active_genome_index_schema(connection)
        snapshot_identity = _insert_source_active_genome_index_metadata(
            connection,
            source_path,
            detection=detection,
            genome_build=genome_build,
            max_records=max_records,
        )
        _insert_genome_bundle_header_lines(connection, manifest=manifest)
        declared = manifest["files"]["variants.parquet"]["rows"]
        sample = max_records if max_records is not None and max_records < declared else None
        stats, chromosome_counts = _populate_genome_bundle_records(
            connection,
            bundle,
            work=agi_path.parent,
            max_records=sample,
        )
        if stats["total_records"] != (declared if sample is None else sample):
            raise ValueError("genome_bundle_row_count_mismatch")
        check_workspace(connection)
        _create_query_indexes(connection)
        _insert_source_stat_rows(connection, stats)
        _mark_source_active_genome_index_completed(connection)
        connection.commit()
    return {
        **snapshot_identity,
        "status": "completed",
        "source": str(source_path),
        "source_format": "genome",
        "agi_path": str(agi_path),
        "schema_version": SCHEMA_VERSION,
        "genome_build": genome_build,
        "genome_schema_version": manifest.get("schema_version"),
        "pipeline_version": manifest.get("pipeline_version"),
        "stats": stats,
        "chromosome_counts": dict(sorted(chromosome_counts.items(), key=lambda item: (_chrom_sort(item[0]), item[0]))),
    }


def _populate_genome_bundle_records(
    connection: sqlite3.Connection,
    bundle: BundleFiles,
    *,
    work: Path,
    max_records: int | None,
) -> tuple[JsonObject, Counter[str]]:
    duckdb = _duckdb_module()
    limit_clause = "" if max_records is None else " limit ?"
    query = f"""
        select
            chrom,
            pos,
            ref,
            alt,
            rsid,
            genotype.gt as gt,
            genotype.phased as phased,
            quality,
            gene.symbol as gene_symbol,
            variant_id
        from read_parquet(?, hive_partitioning=true)
        {limit_clause}
    """
    total = 0
    filters = site_filter_counts()
    variant_records = 0
    reference_records = 0
    no_call_records = 0
    batch: list[tuple[Any, ...]] = []
    chrom_counts: Counter[str] = Counter()
    with closing(bundle.parquet(work)) as partitions, duckdb.connect() as con:
        found = False
        for path in partitions:
            # Recompute the database allowance while this member occupies disk.
            check_workspace(connection)
            found = True
            params: list[Any] = [[str(path)]]
            if max_records is not None:
                params.append(max_records - total)
            cursor = con.execute(query, params)
            while True:
                rows = cursor.fetchmany(50_000)
                if not rows:
                    break
                for row in rows:
                    total += 1
                    record = _genome_bundle_record_row(row, row_index=total)
                    chrom = str(record[0])
                    chrom_counts[chrom] += 1
                    filters[site_filter_bucket(record[_ROW_FILTER])] += 1
                    if record[_ROW_RECORD_KIND] == RECORD_KIND_NO_CALL:
                        no_call_records += 1
                    elif record[_ROW_RECORD_KIND] == RECORD_KIND_REFERENCE_BLOCK:
                        reference_records += 1
                    else:
                        variant_records += 1
                    batch.append(record)
                _insert_record_batch(connection, batch)
                connection.commit()
                batch.clear()
            if max_records is not None and total >= max_records:
                break
        if not found:
            raise ValueError(".genome bundle has no readable variants parquet files")
    stats = {
        "total_records": total,
        "variant_records": variant_records,
        "reference_records": reference_records,
        **filters,
        "no_call_records": no_call_records,
    }
    return stats, chrom_counts


def _genome_bundle_record_row(row: tuple[Any, ...], *, row_index: int) -> tuple[Any, ...]:
    chrom, pos, ref, alt, rsid, gt, phased, quality, gene_symbol, variant_id = row
    if quality is None:
        quality = {}
    if not isinstance(quality, dict):
        raise ValueError("invalid_genome_bundle_quality")
    dp, gq = quality.get("dp"), quality.get("gq")
    chrom = str(chrom or "")
    pos = int(pos)
    ref = normalize_allele(str(ref or "."))
    alt = normalize_alt(str(alt or "."))
    original = _genotype_string(gt, phased=bool(phased))
    info_genes = [str(gene_symbol)] if gene_symbol else []
    info = format_vcf_info({
        "variant_id": variant_id,
        "origin": quality.get("origin"),
        "call_confidence": quality.get("call_confidence"),
        "imputation_r2": quality.get("imputation_r2"),
        "imputation_panel": quality.get("imputation_panel"),
    })
    direct = (
        quality.get("origin") == "observed" and quality.get("call_confidence") == "high"
        and quality.get("imputation_r2") is None and not quality.get("imputation_panel")
    )
    genotype = original
    if not direct:
        genotype = "/".join("." for _ in gt) if isinstance(gt, list) and gt else "."
    record_kind, observed = vcf_call(ref, alt, genotype)
    site_filter = "." if record_kind == RECORD_KIND_NO_CALL else "PASS"
    fmt, sample = "GT", genotype
    if dp is not None or gq is not None:
        fmt = "GT:DP:GQ"
        sample = f"{genotype}:{'.' if dp is None else int(dp)}:{'.' if gq is None else int(gq)}"
    if not direct:
        site_filter = UNVERIFIED_GENOME_CALL
        fmt += ":OGT"
        sample += ":" + original
    return (
        chrom,
        _chrom_sort(chrom),
        pos,
        pos + max(len(ref), 1) - 1,
        rsid or None,
        0,
        "genome",
        json.dumps(info_genes, sort_keys=True),
        info,
        ref,
        alt,
        None,
        site_filter,
        int(record_kind == RECORD_KIND_VARIANT_CALL),
        fmt,
        sample,
        genotype,
        None if dp is None else int(dp),
        None if gq is None else int(gq),
        row_index,
        0,
        record_kind,
        json.dumps(observed),
    )


def _genotype_string(gt: Any, *, phased: bool) -> str:
    if not isinstance(gt, list) or not gt:
        return "."
    separator = "|" if phased else "/"
    return separator.join("." if item is None else str(int(item)) for item in gt)


def _read_manifest(bundle: BundleFiles) -> JsonObject:
    try:
        manifest = json.loads(bundle.manifest())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f".genome bundle manifest could not be read: {bundle.source}") from exc
    if not isinstance(manifest, dict):
        raise ValueError(f".genome bundle manifest is not an object: {bundle.source}")
    schema_version = str(manifest.get("schema_version") or "")
    if not schema_version.startswith("1."):
        raise ValueError(f"unsupported .genome schema_version: {schema_version or '<missing>'}")
    files = manifest.get("files")
    variants = files.get("variants.parquet") if isinstance(files, dict) else None
    count = variants.get("rows") if isinstance(variants, dict) else None
    if type(count) is not int or count < 0:
        raise ValueError("invalid_genome_bundle_row_count")
    return manifest


def _effective_genome_build(requested: str, declared: Any, detected: str | None) -> str:
    builds = {normalize_build(str(label)) for label in (declared, detected) if label is not None}
    if requested and requested.strip().lower() != "auto":
        builds.add(normalize_build(requested))
    if len(builds) > 1:
        raise ValueError("genome_build_mismatch")
    return next(iter(builds), "GRCh38")


_BUNDLE_DECLARATIONS = (
    '##INFO=<ID=variant_id,Number=1,Type=String,Description="Genomi variant identifier">',
    '##INFO=<ID=origin,Number=1,Type=String,Description="Source call origin">',
    '##INFO=<ID=call_confidence,Number=1,Type=String,Description="Source call confidence">',
    '##INFO=<ID=imputation_r2,Number=1,Type=Float,Description="Source imputation R squared">',
    '##INFO=<ID=imputation_panel,Number=1,Type=String,Description="Source imputation panel">',
    '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">',
    '##FORMAT=<ID=DP,Number=1,Type=Integer,Description="Read depth">',
    '##FORMAT=<ID=GQ,Number=1,Type=Integer,Description="Genotype quality">',
    '##FORMAT=<ID=OGT,Number=1,Type=String,Description="Original genotype withheld from direct calls">',
    f'##FILTER=<ID={UNVERIFIED_GENOME_CALL},Description="Source lacks an unambiguous high confidence observation">',
)


def add_bundle_declarations(connection: sqlite3.Connection) -> None:
    header = read_header_from_active_genome_index(connection)
    existing = {line.partition(",")[0] for line in header.meta}
    extra = [line for line in _BUNDLE_DECLARATIONS if line.partition(",")[0] not in existing]
    if extra:
        header.meta.extend(extra)
        connection.execute("delete from source_header_lines")
        _insert_source_header_lines(connection, header)


def _insert_genome_bundle_header_lines(connection: sqlite3.Connection, *, manifest: JsonObject) -> None:
    lines = [
        "##fileformat=VCFv4.2",
        "##source=Genomi .genome bundle",
        "##genomiSourceFormat=genome",
        f"##genomiGenomeSchemaVersion={manifest.get('schema_version') or ''}",
        f"##genomiGenomePipelineVersion={manifest.get('pipeline_version') or ''}",
        *_BUNDLE_DECLARATIONS,
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE",
    ]
    connection.execute("delete from source_header_lines")
    connection.executemany(
        "insert into source_header_lines(line_number, line) values(?, ?)",
        [(index, line) for index, line in enumerate(lines)],
    )


def _duckdb_module():
    try:
        import duckdb
    except ImportError as exc:
        raise ValueError("Reading .genome bundles requires the duckdb Python package.") from exc
    return duckdb
