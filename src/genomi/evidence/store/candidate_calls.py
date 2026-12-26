"""Resolve observations of one candidate allele without pooling genotypes."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from ...active_genome_index.array_genotypes import called_genotype_tokens
from ...active_genome_index.filtering import is_passing_call
from ...active_genome_index.observations import observed_alleles_from_vcf_genotype
from ...runtime.parameters.observations import DEPTH, GQ
from .clinvar_match_provenance import match_basis_from_record
from .helpers import _optional_int_value

Record = dict[str, Any]


def resolve_sample_calls(records: list[Record]) -> tuple[Record, Record]:
    """Choose one intact concordant call, or withhold ambiguous sample fields.

    A match line is a join of a sample observation and a ClinVar record.
    Repeated ClinVar hits for the same call do not constitute more calls.
    """
    provenance = _candidate_match_provenance(records)
    sample = records[0]["sample_variant"]
    issues = sorted({p["locus_issue"] for item in records if (p := item["match_provenance"]).get("locus_issue")})
    if len(records) == 1 and not issues:
        return sample, provenance

    calls: dict[str, Record] = {}
    for item in records:
        observation = item["sample_variant"]
        key = json.dumps([observation, item["match_provenance"]], sort_keys=True)
        calls[key] = item
    if len(calls) == 1 and not issues:
        return sample, provenance

    # Stable ties, including different QUAL, FORMAT or source annotations.
    ordered = [calls[key] for key in sorted(calls)]
    ordered.sort(key=_call_preference, reverse=True)
    samples = [item["sample_variant"] for item in ordered]
    identities = {(row.get("sample_index"), row.get("sample_name")) for row in samples}
    if len(identities) > 1:
        state = "multiple_samples"
    elif "conflicting_genotypes" in issues or len({tuple(sorted(_observed_copies(row))) for row in samples}) > 1:
        state = "discordant"
    elif issues:
        state = "unresolved"
    else:
        state = "concordant"

    if issues:
        provenance["locus_issues"] = issues
    provenance["sample_call_state"] = state
    provenance["sample_calls"] = [_call_summary(item) for item in ordered]
    if state == "concordant":
        provenance["primary_match_basis"] = match_basis_from_record(ordered[0])
        provenance["primary_source_format"] = _record_source_format(ordered[0])
        return samples[0], provenance

    # Never manufacture a consensus from a genotype on one row and quality
    # or depth on another. Keep only shared locus and identifying fields.
    return {
        key: sample.get(key)
        for key in ("chrom", "pos", "ref", "alt", "id", "record_kind")
        if all(row.get(key) == sample.get(key) for row in samples)
    }, provenance


def _observed_copies(sample: Record) -> tuple[str, ...]:
    # Different ALT vectors can encode the same copies with different GT
    # indices. Compare observed bases, ignoring phase for dosage.
    copies = (
        sample.get("observed_alleles")
        or sample.get("agi_record_observed_alleles")
        or sample.get("source_record_observed_alleles")
        or observed_alleles_from_vcf_genotype(
            sample.get("ref"),
            sample.get("agi_record_alt") or sample.get("source_record_alt") or sample.get("alt"),
            sample.get("genotype"),
        )
        or called_genotype_tokens(sample.get("genotype"))
    )
    return tuple(str(base).upper() for base in copies)


def _call_preference(item: Record) -> tuple[bool, bool, int, int]:
    sample = item["sample_variant"]
    depth = _optional_int_value(sample.get("depth"))
    quality = _optional_int_value(sample.get("genotype_quality"))
    return (
        is_passing_call(sample.get("filter") or ".", {"FT": sample.get("genotype_filter")}),
        depth is not None and depth >= DEPTH.value() and quality is not None and quality >= GQ.value(),
        quality if quality is not None else -1,
        depth if depth is not None else -1,
    )


def _call_summary(item: Record) -> Record:
    sample = item["sample_variant"]
    summary = {key: sample[key] for key in (
        "sample_index", "id", "genotype", "depth", "genotype_quality", "filter", "genotype_filter", "qual",
        "record_kind", "agi_record_alt", "source_record_alt",
    ) if sample.get(key) is not None}
    summary["match_basis"] = match_basis_from_record(item)
    if source_format := _record_source_format(item):
        summary["source_format"] = source_format
    if copies := _observed_copies(sample):
        summary["observed_alleles"] = list(copies)
    return summary


def _candidate_match_provenance(records: list[dict[str, Any]]) -> dict[str, Any]:
    match_basis: Counter[str] = Counter(match_basis_from_record(item) for item in records)
    source_formats: Counter[str] = Counter(
        source_format for item in records if (source_format := _record_source_format(item))
    )
    source_record_formats: Counter[str] = Counter(
        source_format for item in records if (source_format := _record_source_record_format(item))
    )
    agi_record_formats: Counter[str] = Counter(
        source_format for item in records if (source_format := _record_agi_record_format(item))
    )
    primary_match_basis = _primary_counter_value(match_basis)
    if primary_match_basis is None:
        raise ValueError("ClinVar candidate group has no match_basis records")
    return {
        "primary_match_basis": primary_match_basis,
        "primary_source_format": _primary_counter_value(source_formats),
        "match_basis_counts": match_basis.most_common(),
        "source_format_counts": source_formats.most_common(),
        "source_record_format_counts": source_record_formats.most_common(),
        "agi_record_format_counts": agi_record_formats.most_common(),
    }


def _record_source_format(item: dict[str, Any]) -> str | None:
    provenance = item.get("match_provenance") if isinstance(item.get("match_provenance"), dict) else {}
    source_record = provenance.get("source_record") if isinstance(provenance.get("source_record"), dict) else {}
    agi_record = provenance.get("agi_record") if isinstance(provenance.get("agi_record"), dict) else {}
    source_format = (
        provenance.get("source_format")
        or source_record.get("source_format")
        or agi_record.get("source_format")
    )
    return str(source_format) if source_format else None


def _record_source_record_format(item: dict[str, Any]) -> str | None:
    sample = item.get("sample_variant") if isinstance(item.get("sample_variant"), dict) else {}
    provenance = item.get("match_provenance") if isinstance(item.get("match_provenance"), dict) else {}
    source_record = provenance.get("source_record") if isinstance(provenance.get("source_record"), dict) else {}
    source_format = sample.get("source_record_format") or source_record.get("format")
    return str(source_format) if source_format else None


def _record_agi_record_format(item: dict[str, Any]) -> str | None:
    sample = item.get("sample_variant") if isinstance(item.get("sample_variant"), dict) else {}
    provenance = item.get("match_provenance") if isinstance(item.get("match_provenance"), dict) else {}
    agi_record = provenance.get("agi_record") if isinstance(provenance.get("agi_record"), dict) else {}
    source_format = sample.get("agi_record_format") or agi_record.get("format")
    return str(source_format) if source_format else None


def _primary_counter_value(counter: Counter[str]) -> str | None:
    if not counter:
        return None
    return counter.most_common(1)[0][0]
