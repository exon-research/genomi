from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from ...active_genome_index.active_genome_index import (
    ActiveGenomeIndexReader,
)
from ...active_genome_index.filtering import PASSING_FILTER_VALUES, is_passing_call, is_passing_filter
from ...active_genome_index.identity import source_content_sha256
from ...active_genome_index.observations import normalize_allele, observed_alleles_from_vcf_genotype
from ...active_genome_index.vcf import parse_sample
from ...clinvar_match_model import ClinVarLifters, lift_probe
from ...runtime.external import file_metadata
from ...runtime.handoff import evidence_context
from ...runtime.paths import run_output_path
from ...runtime.static_dependencies import infer_genome_build_from_metadata, infer_genome_build_from_vcf
from ...runtime.liftover import normalize_build

from .clinvar_index import IncompleteClinVarRelease
from .clinvar_join import _write_clinvar_active_genome_index_direct_matches
from .clinvar_records import has_sites_only_source
from .clinvar_files import cached_matches, match_writer, require_output_outside_store, require_separate_output
from .constants import CLINVAR_MATCH_RULE_SET_VERSION, CLINVAR_TRIMMED_QUERY_VERSION
from .helpers import (
    _iter_vcf_record_groups,
    _none_if_dot,
)
from .connection import (
    _clinvar_cache_identity,
    _clinvar_snapshot,
    _ensure_schema,
    connect_evidence,
)
from .clinvar_query import (
    _query_clinvar_exact_rows,
)
from .clinvar_match_provenance import (
    MATCH_BASIS_EXACT_ALLELE,
    MATCH_BASIS_LIFTOVER_EXACT_ALLELE,
    MATCH_BASIS_LIFTOVER_MULTIALLELIC_ALT,
    MATCH_BASIS_MULTIALLELIC_ALT,
    build_clinvar_match_payload,
)


def match_filter_coverage(pass_only: bool) -> dict[str, Any]:
    """Keep an omitted trailing FT ("") distinct from an absent FORMAT key (None)."""
    if not pass_only:
        return {"pass_only": False}
    values = sorted(PASSING_FILTER_VALUES)
    return {"pass_only": True, "accepted_filters": {"FILTER": values, "FORMAT/FT": [*values, "", None]}}


def _match_builds(
    evidence: dict[str, Any], requested: str | None, cache: str | None, *declarations: str | None,
) -> tuple[str, str]:
    """Bind both inputs before deciding whether their alleles require liftover."""
    if evidence.get("max_records") is not None or not evidence.get("record_count") or not evidence.get("genome_build"):
        raise IncompleteClinVarRelease("Personal matching requires a complete ClinVar release.")
    target = normalize_build(evidence["genome_build"])
    if cache and cache != "auto" and normalize_build(cache) != target:
        raise ValueError("Requested ClinVar build differs from the imported release.")
    sample = {normalize_build(b) for b in (requested, *declarations) if b and b != "auto"}
    if len(sample) > 1:
        raise ValueError("Conflicting sample genome builds.")
    # The original file API defaults to GRCh38 for inputs without metadata.
    return next(iter(sample), "GRCh38"), target


def match_clinvar_variants(
    vcf_path: str | Path,
    evidence_db: str | Path,
    output_path: str | Path | None = None,
    *,
    genome_build: str | None = None,
    cache_genome_build: str | None = None,
    pass_only: bool = True,
    max_records: int | None = None,
    max_evidence_per_allele: int | None = None,
    progress_every: int | None = None,
    progress: Any = None,
    force: bool = False,
) -> dict[str, Any]:
    vcf_path = Path(vcf_path)
    evidence_db = Path(evidence_db)
    if not vcf_path.exists():
        raise FileNotFoundError(vcf_path)
    if not evidence_db.exists():
        raise FileNotFoundError(evidence_db)

    output_path = Path(output_path) if output_path is not None else run_output_path(vcf_path, "clinvar.matches.jsonl")
    require_separate_output(output_path, vcf_path, evidence_db)
    output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    manifest_path = Path(f"{output_path}.genomi-manifest.json")
    with connect_evidence(evidence_db) as connection:
        require_output_outside_store(output_path, connection)
        _ensure_schema(connection, materialize_clinvar=True)
        clinvar_identity = _clinvar_cache_identity(connection)
    genome_build, cache_build = _match_builds(
        clinvar_identity, genome_build, cache_genome_build, infer_genome_build_from_vcf(vcf_path),
    )
    lifter = None
    if cache_build != genome_build:
        lifter = ClinVarLifters.for_builds(genome_build, cache_build)
    cache_expected = {
        "step": "match_clinvar",
        "rule_set_version": CLINVAR_MATCH_RULE_SET_VERSION,
        "input_vcf": file_metadata(vcf_path),
        "sample_input_id": source_content_sha256(vcf_path),
        "evidence_db": str(evidence_db),
        "clinvar_evidence": clinvar_identity,
        "output": str(output_path),
        "genome_build": genome_build,
        "cache_genome_build": cache_build,
        **match_filter_coverage(pass_only),
        "max_records": max_records,
        "max_evidence_per_allele": max_evidence_per_allele,
    }
    if lifter is not None:
        cache_expected["chain_sha256"] = lifter.digests
    if not force:
        cached = cached_matches(output_path, cache_expected)
        if cached is not None:
            return {
                "status": "cached",
                "output": str(output_path),
                "manifest_path": str(manifest_path),
                "stats": cached["stats"],
                "evidence_context": evidence_context(
                    "static",
                    reason="ClinVar exact matches can be summarized and scanned into deterministic candidate inventory.",
                ),
            }

    scanned_records = 0
    skipped_non_pass = 0
    queried_alleles = 0
    matched_alleles = 0
    written_records = 0
    lifted_alleles = 0
    lift_dropped_alleles = 0
    clinvar_sites_only = has_sites_only_source(clinvar_identity)
    with (
        match_writer(output_path, vcf_path, cache_expected) as (handle, stats),
        _clinvar_snapshot(evidence_db, clinvar_identity) as connection,
    ):
        require_output_outside_store(output_path, connection)
        if source_content_sha256(vcf_path) != cache_expected["sample_input_id"]:
            raise RuntimeError("Sample changed before ClinVar matching.")
        for record, sample_records in _iter_vcf_record_groups(vcf_path):
            if max_records is not None and scanned_records >= max_records:
                break
            scanned_records += 1

            if pass_only and not is_passing_filter(record["filter"]):
                skipped_non_pass += 1
                continue

            sample_contexts = []
            for sample_record in sample_records:
                sample_fields = parse_sample(sample_record.get("format", ""), sample_record.get("sample", ""))
                if pass_only and not is_passing_call(record["filter"], sample_fields):
                    continue
                source_record = {
                    "chrom": record["chrom"],
                    "pos": int(record["pos"]),
                    "ref": record["ref"],
                    "alt": record["alt"],
                    "format": sample_record.get("format"),
                    "genotype": sample_fields.get("GT"),
                    "source_format": "vcf",
                }
                observed_alleles = observed_alleles_from_vcf_genotype(
                    record["ref"],
                    record["alt"],
                    sample_fields.get("GT"),
                )
                source_record["observed_alleles"] = observed_alleles
                sample_contexts.append((sample_record, sample_fields, source_record, set(observed_alleles)))
            if pass_only and sample_records and not sample_contexts:
                skipped_non_pass += 1
                continue
            ref = normalize_allele(record["ref"])
            for raw_alt in record["alt"].split(","):
                alt = normalize_allele(raw_alt)
                if alt in ("", "."):
                    continue
                carrying_samples = [context for context in sample_contexts if alt in context[3]]
                if not carrying_samples:
                    continue
                queried_alleles += 1
                query_chrom = record["chrom"]
                query_pos = int(record["pos"])
                lifted = None
                if lifter is not None:
                    lifted = lift_probe(lifter, query_chrom, query_pos, ref, alt)
                    if lifted is None:
                        lift_dropped_alleles += 1
                        continue
                    lifted_alleles += 1
                    query_chrom = lifted.chrom
                    query_pos = lifted.pos
                rows = _query_clinvar_exact_rows(
                    connection,
                    chrom=query_chrom,
                    pos=query_pos,
                    ref=lifted.ref if lifted else ref,
                    alt=lifted.alt if lifted else alt,
                    genome_build=cache_build,
                    limit=max_evidence_per_allele,
                    include_info=True,
                )
                if not rows:
                    continue

                matched_alleles += 1
                for sample_record, sample_fields, source_record, _observed in carrying_samples:
                    is_multiallelic_alt = "," in str(record["alt"] or "")
                    if lifter is not None:
                        match_basis = (
                            MATCH_BASIS_LIFTOVER_MULTIALLELIC_ALT
                            if is_multiallelic_alt
                            else MATCH_BASIS_LIFTOVER_EXACT_ALLELE
                        )
                    else:
                        match_basis = MATCH_BASIS_MULTIALLELIC_ALT if is_multiallelic_alt else MATCH_BASIS_EXACT_ALLELE
                    for row in rows:
                        sample_variant = {
                            "chrom": record["chrom"],
                            "pos": int(record["pos"]),
                            "id": _none_if_dot(record["id"]),
                            "sample_index": sample_record.get("sample_index"),
                            "sample_name": sample_record.get("sample_name"),
                            "ref": ref,
                            "alt": alt,
                            "qual": _none_if_dot(record["qual"]),
                            "filter": record["filter"],
                            "genotype": sample_fields.get("GT"),
                            "depth": sample_fields.get("DP"),
                            "genotype_quality": sample_fields.get("GQ"),
                            "genome_build": genome_build,
                        }
                        if "FT" in sample_fields:
                            sample_variant["genotype_filter"] = sample_fields["FT"]
                        liftover = None
                        if lifted is not None:
                            liftover = {
                                "source_build": genome_build,
                                "target_build": cache_build,
                                "lifted_chrom": query_chrom,
                                "lifted_pos": query_pos,
                                "chain": "UCSC pyliftover",
                                "strand": lifted.strand,
                            }
                        payload = build_clinvar_match_payload(
                            sample_variant=sample_variant,
                            sample_count=len(sample_records),
                            clinvar=dict(row),
                            match_basis=match_basis,
                            source_format="vcf",
                            source_record=source_record,
                            clinvar_sites_only=clinvar_sites_only,
                            liftover=liftover,
                        )
                        handle.write(json.dumps(payload, sort_keys=True) + "\n")
                        written_records += 1

            if progress_every is not None and progress is not None and scanned_records % progress_every == 0:
                progress(scanned_records, queried_alleles, matched_alleles)

        stats.update(
            scanned_records=scanned_records,
            skipped_non_pass_records=skipped_non_pass,
            queried_alleles=queried_alleles,
            matched_alleles=matched_alleles,
            written_records=written_records,
            lifted_alleles=lifted_alleles,
            lift_dropped_alleles=lift_dropped_alleles,
        )
    return {
        "status": "completed",
        "output": str(output_path),
        "manifest_path": str(manifest_path),
        "stats": stats,
        "evidence_context": evidence_context(
            "static",
            reason="ClinVar exact matches can be summarized and scanned into deterministic candidate inventory.",
        ),
    }


def match_clinvar_variants_from_active_genome_index(
    reader: ActiveGenomeIndexReader,
    evidence_db: str | Path,
    output_path: str | Path,
    *,
    genome_build: str | None = None,
    cache_genome_build: str | None = None,
    pass_only: bool = True,
    max_records: int | None = None,
    max_evidence_per_allele: int | None = None,
    batch_size: int = 25_000,
    force: bool = False,
    include_trimmed_sample_alleles: bool = False,
) -> dict[str, Any]:
    agi_path = reader.agi_path
    evidence_db = Path(evidence_db)
    output_path = Path(output_path)
    if not agi_path.exists():
        raise FileNotFoundError(agi_path)
    if not evidence_db.exists():
        raise FileNotFoundError(evidence_db)
    if batch_size <= 0:
        raise ValueError("batch_size must be greater than zero")
    reader.ensure_ready()

    require_separate_output(output_path, agi_path, evidence_db)
    output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    manifest_path = Path(f"{output_path}.genomi-manifest.json")
    with connect_evidence(evidence_db) as connection:
        require_output_outside_store(output_path, connection)
        _ensure_schema(connection, materialize_clinvar=True)
        clinvar_identity = _clinvar_cache_identity(connection)
    genome_build, cache_build = _match_builds(
        clinvar_identity, genome_build, cache_genome_build, reader.genome_build,
        infer_genome_build_from_metadata(reader.header().meta),
    )
    cross_build = cache_build != genome_build
    if include_trimmed_sample_alleles and cross_build:
        raise ValueError("Sample padding comparison requires a same-build release.")
    lifter = None
    if cross_build:
        lifter = ClinVarLifters.for_builds(genome_build, cache_build)
    cache_expected = {
        "step": "match_clinvar_from_active_genome_index",
        "rule_set_version": CLINVAR_TRIMMED_QUERY_VERSION if include_trimmed_sample_alleles else CLINVAR_MATCH_RULE_SET_VERSION,
        "input_active_genome_index": file_metadata(agi_path),
        "sample_input_id": reader.readiness["agi_snapshot_id"],
        "evidence_db": str(evidence_db),
        "clinvar_evidence": clinvar_identity,
        "output": str(output_path),
        "genome_build": genome_build,
        "cache_genome_build": cache_build,
        **match_filter_coverage(pass_only),
        "max_records": max_records,
        "max_evidence_per_allele": max_evidence_per_allele,
        "batch_size": batch_size,
    }
    if lifter is not None:
        cache_expected["chain_sha256"] = lifter.digests
    if not force:
        cached = cached_matches(output_path, cache_expected)
        if cached is not None:
            return {
                "status": "cached",
                "output": str(output_path),
                "manifest_path": str(manifest_path),
                "stats": cached["stats"],
                "clinvar_evidence": clinvar_identity,
                "evidence_context": evidence_context(
                    "static",
                    reason="Active Genome Index ClinVar matches include explicit provenance and can be summarized into deterministic candidate inventory.",
                ),
            }

    scanned_records = 0
    skipped_non_pass = 0
    queried_alleles = 0
    matched_alleles = 0
    written_records = 0
    lifted_alleles = 0
    lift_dropped_alleles = 0
    with (
        match_writer(output_path, agi_path, cache_expected) as (handle, stats),
        _clinvar_snapshot(evidence_db, clinvar_identity) as evidence_connection,
    ):
        require_output_outside_store(output_path, evidence_connection)
        staged = reader.stage_clinvar_match_records(evidence_connection)
        skipped_non_pass = reader.count_selected_clinvar_non_pass_records(
            evidence_connection,
            pass_only=pass_only,
            max_records=max_records,
        )
        selection_params = (max_records,) if max_records is not None else ()
        stats_row = evidence_connection.execute(
            f"""
            {reader.clinvar_match_records_cte_sql(pass_only=pass_only, max_records=max_records)}
            select
                (select count(*) from selected_agi_records) as scanned_records,
                (select count(distinct clinvar_batch_id) from selected_records) as queried_alleles
            """,
            selection_params,
        ).fetchone()
        scanned_records = int(stats_row["scanned_records"])
        queried_alleles = int(stats_row["queried_alleles"])

        if lifter is not None:
            lifted_alleles, lift_dropped_alleles = reader.populate_lifted_clinvar_match_records_table(
                evidence_connection,
                lifter=lifter,
                pass_only=pass_only,
                max_records=max_records,
            )

        direct_stats = _write_clinvar_active_genome_index_direct_matches(
            reader,
            evidence_connection,
            handle,
            pass_only=pass_only,
            max_records=max_records,
            genome_build=cache_build,
            max_evidence_per_allele=max_evidence_per_allele,
            source_format=staged.get("source_format"),
            clinvar_sites_only=has_sites_only_source(clinvar_identity),
            include_trimmed_sample_alleles=include_trimmed_sample_alleles,
            cross_build=cross_build,
            sample_build=genome_build,
        )
        matched_alleles += direct_stats["matched_alleles"]
        written_records += direct_stats["written_records"]


        stats.update(
            scanned_records=scanned_records,
            skipped_non_pass_records=skipped_non_pass,
            queried_alleles=queried_alleles,
            matched_alleles=matched_alleles,
            written_records=written_records,
            lifted_alleles=lifted_alleles,
            lift_dropped_alleles=lift_dropped_alleles,
        )
    return {
        "status": "completed",
        "input_active_genome_index": {"hidden_agi_path": True},
        "output": str(output_path),
        "manifest_path": str(manifest_path),
        "stats": stats,
        "clinvar_evidence": clinvar_identity,
        "evidence_context": evidence_context(
            "static",
            reason="Active Genome Index ClinVar matches include explicit provenance and can be summarized into deterministic candidate inventory.",
        ),
    }
