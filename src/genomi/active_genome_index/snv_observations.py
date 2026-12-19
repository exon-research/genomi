"""Typed AGI-owned streaming of observed SNV alleles for whole-genome prediction matching.

Streams single-sample, uncapped variant records chromosome by chromosome without
exposing raw SQLite rows or rowids outside ``active_genome_index``. Every
carried alternate allele is decoded from the sample genotype, multiallelic
records are split into observed alleles only, and non-SNV or unsupported-contig
alleles are counted explicitly in the audit summary.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Iterator

from .filtering import is_passing_call, is_passing_filter
from .observations import observed_alleles_from_record, observed_alleles_from_vcf_genotype
from .vcf import parse_sample

JsonObject = dict[str, Any]

_BASES = frozenset({"A", "C", "G", "T"})
_NUCLEAR_CONTIGS: tuple[str, ...] = (
    *(f"chr{n}" for n in range(1, 23)),
    "chrX",
    "chrY",
)
NUCLEAR_CONTIG_SET: frozenset[str] = frozenset(_NUCLEAR_CONTIGS)
_ARRAY_RECORD_KINDS = frozenset({"array_call", "array_no_call"})


@dataclass
class ObservedSnvAllele:
    """Aggregated AGI observation summary for one canonical (chrom, pos, ref, alt) SNV."""

    chrom: str
    pos: int
    ref: str
    alt: str
    is_pass: bool
    depth: int | None = None
    genotype_quality: int | None = None
    genotype: str | None = None
    filter: str | None = None
    observation_count: int = 1
    has_conflict: bool = False

    def merge(self, other: ObservedSnvAllele) -> None:
        if self.is_pass != other.is_pass or (
            self.genotype and other.genotype and self.genotype != other.genotype
        ):
            self.has_conflict = True
        prefer_other = other.is_pass and not self.is_pass
        if prefer_other:
            self.is_pass = True
            self.genotype = other.genotype or self.genotype
            self.filter = other.filter or self.filter
        else:
            if not self.genotype and other.genotype:
                self.genotype = other.genotype
            if not self.filter and other.filter:
                self.filter = other.filter
        if other.depth is not None and (self.depth is None or other.depth > self.depth):
            self.depth = other.depth
        if other.genotype_quality is not None and (
            self.genotype_quality is None or other.genotype_quality > self.genotype_quality
        ):
            self.genotype_quality = other.genotype_quality
        self.observation_count += other.observation_count


@dataclass
class SnvObservationAudit:
    """Explicit accounting of every variant record scanned from the AGI."""

    total_variant_records: int = 0
    observed_snv_alleles: int = 0
    out_of_scope_non_snv_alleles: int = 0
    out_of_scope_contig_alleles: int = 0
    ambiguous_or_missing_gt_records: int = 0
    unsupported_array_records: int = 0
    conflicting_snv_alleles: int = 0
    chromosomes_observed: list[str] = field(default_factory=list)

    def to_dict(self) -> JsonObject:
        return {
            "total_variant_records": self.total_variant_records,
            "observed_snv_alleles": self.observed_snv_alleles,
            "out_of_scope_non_snv_alleles": self.out_of_scope_non_snv_alleles,
            "out_of_scope_contig_alleles": self.out_of_scope_contig_alleles,
            "ambiguous_or_missing_gt_records": self.ambiguous_or_missing_gt_records,
            "unsupported_array_records": self.unsupported_array_records,
            "conflicting_snv_alleles": self.conflicting_snv_alleles,
            "chromosomes_observed": list(self.chromosomes_observed),
        }


def canonical_nuclear_chrom(chrom: str) -> str | None:
    """Normalize a primary nuclear contig name to UCSC ``chr1``..``chrY``, or None if outside."""
    raw = str(chrom or "").strip()
    if not raw:
        return None
    stripped = raw[3:] if raw.lower().startswith("chr") else raw
    upper = stripped.upper()
    if upper in {"X", "Y"}:
        return f"chr{upper}"
    if upper.isdigit():
        number = int(upper)
        if 1 <= number <= 22:
            return f"chr{number}"
    return None


def read_agi_origin_snapshot_id(connection: sqlite3.Connection) -> str | None:
    """Return ``agi_origin_snapshot_id`` when this index was restored from a portable backup/transfer."""
    row = connection.execute(
        "select value from metadata where key = 'agi_origin_snapshot_id'"
    ).fetchone()
    if row is None or row["value"] in (None, ""):
        return None
    raw = str(row["value"])
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError:
        decoded = raw
    value = str(decoded or "").strip()
    return value or None


def iter_observed_snv_alleles_by_chrom(
    connection: sqlite3.Connection,
    *,
    chromosomes: set[str] | None = None,
    audit: SnvObservationAudit | None = None,
) -> Iterator[tuple[str, dict[tuple[int, str, str], ObservedSnvAllele]]]:
    """Yield ``(canonical_chrom, {(pos, ref, alt): ObservedSnvAllele})`` in genomic order.

    Includes both PASS and non-PASS observations so downstream queries can vary
    filter/depth/GQ thresholds without re-scanning external prediction files.
    """
    tracker = audit if audit is not None else SnvObservationAudit()
    current_chrom: str | None = None
    bucket: dict[tuple[int, str, str], ObservedSnvAllele] = {}
    seen_chroms: set[str] = set()

    cursor = connection.execute(
        """
        select chrom, pos, ref, alt, filter, format, sample, genotype,
               depth, genotype_quality, record_kind, observed_alleles
        from records
        where is_variant = 1
        order by chrom_sort, pos, offset, sample_index
        """
    )

    for row in cursor:
        tracker.total_variant_records += 1
        record_kind = str(row["record_kind"] or "")
        ref = str(row["ref"] or "").strip().upper()
        alt_raw = str(row["alt"] or "").strip()
        if record_kind in _ARRAY_RECORD_KINDS and (not ref or ref == "." or not alt_raw or alt_raw == "."):
            tracker.unsupported_array_records += 1
            continue

        canonical = canonical_nuclear_chrom(str(row["chrom"] or ""))
        if chromosomes is not None and canonical not in chromosomes:
            continue

        genotype = row["genotype"]
        called = observed_alleles_from_record({"observed_alleles": row["observed_alleles"]})
        if not called:
            called = observed_alleles_from_vcf_genotype(ref, alt_raw, genotype)
        carried_alts = list(dict.fromkeys(allele for allele in called if allele and allele != ref))
        if not carried_alts:
            tracker.ambiguous_or_missing_gt_records += 1
            continue

        if canonical is None:
            tracker.out_of_scope_contig_alleles += len(carried_alts)
            continue

        if current_chrom is not None and canonical != current_chrom:
            yield from _flush_chrom(current_chrom, bucket, tracker, seen_chroms)
            bucket = {}
        current_chrom = canonical

        fmt = str(row["format"] or "")
        site_filter = str(row["filter"] or ".")
        if "FT" in fmt and row["sample"]:
            sample_fields = parse_sample(fmt, str(row["sample"]))
            passing = is_passing_call(site_filter, sample_fields)
        else:
            passing = is_passing_filter(site_filter)

        pos = int(row["pos"])
        depth = int(row["depth"]) if row["depth"] is not None else None
        gq = int(row["genotype_quality"]) if row["genotype_quality"] is not None else None
        gt_text = str(genotype) if genotype is not None else None

        for allele in carried_alts:
            alt = allele.upper()
            if len(ref) == 1 and len(alt) == 1 and ref in _BASES and alt in _BASES and ref != alt:
                key = (pos, ref, alt)
                obs = ObservedSnvAllele(
                    chrom=canonical,
                    pos=pos,
                    ref=ref,
                    alt=alt,
                    is_pass=passing,
                    depth=depth,
                    genotype_quality=gq,
                    genotype=gt_text,
                    filter=site_filter,
                )
                existing = bucket.get(key)
                if existing is None:
                    bucket[key] = obs
                else:
                    existing.merge(obs)
            else:
                tracker.out_of_scope_non_snv_alleles += 1

    if current_chrom is not None and bucket:
        yield from _flush_chrom(current_chrom, bucket, tracker, seen_chroms)


def _flush_chrom(
    chrom: str,
    bucket: dict[tuple[int, str, str], ObservedSnvAllele],
    tracker: SnvObservationAudit,
    seen_chroms: set[str],
) -> Iterator[tuple[str, dict[tuple[int, str, str], ObservedSnvAllele]]]:
    if not bucket:
        return
    tracker.observed_snv_alleles += len(bucket)
    tracker.conflicting_snv_alleles += sum(1 for item in bucket.values() if item.has_conflict)
    if chrom not in seen_chroms:
        seen_chroms.add(chrom)
        tracker.chromosomes_observed.append(chrom)
    yield chrom, bucket
