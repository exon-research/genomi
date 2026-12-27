from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ....active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    open_reader,
)
from ._common import JsonObject, PHARMCAT_VCF_REQUIREMENTS_URL, _size


def _input_preflight(
    agi_path: str | Path,
    *,
    scan_records: int = 100,
) -> JsonObject:
    # Self-sufficient: read the header and a record sample from the structured
    # Active Genome Index alone — never the intake or the canonical bgzip.
    agi_path = Path(agi_path).expanduser()
    if not agi_path.exists():
        return {
            "status": "requires_active_genome_index",
            "input": {"hidden_agi_path": True},
            "warnings": ["missing_active_genome_index:run_parse_source_first"],
        }
    stats: dict[str, int] = {
        "records_scanned": 0,
        "records_with_gt": 0,
        "records_with_dp": 0,
        "records_with_gq": 0,
        "pass_records": 0,
        "non_pass_filter_records": 0,
        "variant_records": 0,
        "indel_records": 0,
        "symbolic_alt_records": 0,
        "chr_prefixed_record_chroms": 0,
        "bare_record_chroms": 0,
    }
    format_keys: set[str] = set()
    filters: dict[str, int] = {}
    header = None
    try:
        reader = open_reader(agi_path, need=ActiveGenomeIndexNeed.VARIANT)
        header = reader.header()
        rows = reader.preflight_records(limit=scan_records)
        for row in rows:
            chrom = str(row["chrom"])
            filt = str(row["filter"])
            alts = [a for a in str(row["alt"] or "").split(",") if a not in ("", ".")]
            stats["records_scanned"] += 1
            stats["variant_records"] += int(bool(row["is_variant"]))
            stats["pass_records"] += int(row["is_passing_call"])
            stats["non_pass_filter_records"] += int(not row["is_passing_call"])
            stats["chr_prefixed_record_chroms"] += int(chrom.lower().startswith("chr"))
            stats["bare_record_chroms"] += int(not chrom.lower().startswith("chr"))
            stats["symbolic_alt_records"] += int(any(_is_symbolic_alt(alt) for alt in alts))
            stats["indel_records"] += int(_is_indel_record(str(row["ref"]), alts))
            filters[filt] = filters.get(filt, 0) + 1
            for key in str(row["format"]).split(":") if row["format"] else []:
                if key:
                    format_keys.add(key)
            stats["records_with_gt"] += int(bool(row["genotype"]))
            stats["records_with_dp"] += int(row["depth"] is not None)
            stats["records_with_gq"] += int(row["genotype_quality"] is not None)
    except (OSError, ValueError, sqlite3.Error):
        return {
            "status": "header_unavailable" if header is None else "scan_unavailable",
            "input": {"hidden_agi_path": True, "size_bytes": _size(agi_path)},
            "header": _header_preflight(header) if header is not None else None,
            "warnings": ["active_genome_index_preflight_read_failed:rerun_parse_source"],
        }

    warnings = []
    if not header.samples:
        warnings.append("missing_sample_columns:pharmcat_sample_calling_requires_genotypes")
    if stats["records_scanned"] and not stats["records_with_gt"]:
        warnings.append("missing_gt_fields:pharmcat_sample_calling_requires_genotypes")
    if header.first_meta_value("reference") is None and header.first_meta_value("referenceInfo") is None:
        warnings.append("missing_reference_metadata:confirm_grch38_before_pharmcat")
    if stats["non_pass_filter_records"]:
        warnings.append("non_pass_filter_records:review_quality_filter_context")
    if _chrom_style_from_header_or_records(header, stats) != "chr_prefixed":
        warnings.append("non_chr_prefixed_chromosomes:normalize_for_pharmcat")
    if stats["indel_records"] or stats["symbolic_alt_records"]:
        warnings.append("complex_variant_representation:review_pharmcat_normalization_requirements")
    requirement_checks = _pharmcat_requirement_checks(header, stats)
    return {
        "status": "completed",
        "input": {
            "hidden_agi_path": True,
            "size_bytes": _size(agi_path),
        },
        "header": _header_preflight(header),
        "scan_record_limit": scan_records,
        "scan_summary": stats,
        "format_keys_observed": sorted(format_keys),
        "filters_observed": filters,
        "pharmcat_requirement_checks": requirement_checks,
        "warnings": warnings,
    }


def _pharmcat_requirement_checks(header: Any, stats: dict[str, int]) -> list[JsonObject]:
    reference_text = " ".join(
        value
        for value in [
            header.first_meta_value("reference"),
            header.first_meta_value("referenceInfo"),
        ]
        if value
    ).lower()
    sample_count = len(header.samples)
    chrom_style = _chrom_style_from_header_or_records(header, stats)
    return [
        {
            "id": "grch38_assembly",
            "status": "ready" if any(token in reference_text for token in ("grch38", "hg38", "b38")) else "needs_grch38_confirmation",
            "evidence": {
                "reference": header.first_meta_value("reference"),
                "referenceInfo": header.first_meta_value("referenceInfo"),
            },
            "source_url": PHARMCAT_VCF_REQUIREMENTS_URL,
        },
        {
            "id": "required_columns_and_gt",
            "status": "ready" if sample_count and stats["records_with_gt"] else "needs_sample_gt_fields",
            "evidence": {
                "sample_count": sample_count,
                "records_with_gt": stats["records_with_gt"],
            },
            "source_url": PHARMCAT_VCF_REQUIREMENTS_URL,
        },
        {
            "id": "required_pgx_positions",
            "status": "requires_missing_pgx_position_review",
            "evidence": {"records_scanned": stats["records_scanned"]},
            "next_evidence": "Inspect pharmacogenomics.run_pharmcat artifacts.missing_pgx_positions after execution.",
            "source_url": PHARMCAT_VCF_REQUIREMENTS_URL,
        },
        {
            "id": "variant_representation",
            "status": "requires_normalization_review" if stats["indel_records"] or stats["symbolic_alt_records"] else "ready_for_scanned_records",
            "evidence": {
                "indel_records": stats["indel_records"],
                "symbolic_alt_records": stats["symbolic_alt_records"],
            },
            "source_url": PHARMCAT_VCF_REQUIREMENTS_URL,
        },
        {
            "id": "chromosome_prefix",
            "status": "ready" if chrom_style == "chr_prefixed" else "needs_chr_prefixed_chromosomes",
            "evidence": {"chrom_style": chrom_style},
            "source_url": PHARMCAT_VCF_REQUIREMENTS_URL,
        },
        {
            "id": "quality_filter_review",
            "status": "ready" if not stats["non_pass_filter_records"] else "review_filtered_records",
            "evidence": {"non_pass_filter_records": stats["non_pass_filter_records"]},
            "source_url": PHARMCAT_VCF_REQUIREMENTS_URL,
        },
    ]


def _chrom_style_from_header_or_records(header: Any, stats: dict[str, int]) -> str:
    header_style = _contig_style(header.contigs())
    if header_style != "unknown":
        return header_style
    prefixed = stats.get("chr_prefixed_record_chroms", 0)
    bare = stats.get("bare_record_chroms", 0)
    if prefixed and not bare:
        return "chr_prefixed"
    if bare and not prefixed:
        return "bare"
    if bare and prefixed:
        return "mixed"
    return "unknown"


def _is_indel_record(ref: str, alts: list[str]) -> bool:
    return any(not _is_symbolic_alt(alt) and (len(ref) != 1 or len(alt) != 1) for alt in alts)


def _is_symbolic_alt(alt: str) -> bool:
    return alt.startswith("<") or alt in {"*", "."}


def _header_preflight(header: Any) -> JsonObject:
    contigs = header.contigs()
    return {
        "fileformat": header.first_meta_value("fileformat"),
        "reference": header.first_meta_value("reference"),
        "referenceInfo": header.first_meta_value("referenceInfo"),
        "sample_count": len(header.samples),
        "samples": header.samples[:10],
        "contig_count": len(contigs),
        "contigs": contigs[:10],
        "contig_style": _contig_style(contigs),
    }


def _contig_style(contigs: list[str]) -> str:
    if not contigs:
        return "unknown"
    chr_prefixed = sum(1 for contig in contigs if contig.lower().startswith("chr"))
    if chr_prefixed == len(contigs):
        return "chr_prefixed"
    if chr_prefixed == 0:
        return "bare"
    return "mixed"
