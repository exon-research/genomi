"""Resolve observations of one candidate allele without pooling genotypes."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from ...active_genome_index.anchor_calls import AnchorCall, reconcile_calls
from ...active_genome_index.array_genotypes import called_genotype_tokens
from ...active_genome_index.filtering import call_sort_key
from ...active_genome_index.observations import observed_alleles_from_vcf_genotype
from ...coordinates import is_rsid
from ...runtime.parameters.observations import DEPTH, GQ
from .clinvar_match_provenance import match_basis_from_record
from .helpers import _optional_int_value

Record = dict[str, Any]


def resolve_sample_calls(records: list[Record], *, multiple_samples: bool = False) -> tuple[Record, Record]:
    """Choose one intact concordant call, or withhold ambiguous sample fields.

    A match line is a join of a sample observation and a ClinVar record.
    Repeated ClinVar hits for the same call do not constitute more calls.
    """
    provenance = _candidate_match_provenance(records)
    sample = records[0]["sample_variant"]
    multiple_samples = multiple_samples or any(item["match_provenance"].get("sample_count", 1) > 1 for item in records)
    issues = sorted({p["locus_issue"] for item in records if (p := item["match_provenance"]).get("locus_issue")})
    if len(records) == 1 and not issues and not multiple_samples:
        return sample, provenance

    calls: dict[str, Record] = {}
    for item in records:
        # Keep physical location out of evidence counts and quality ties.
        observation = {k: v for k, v in item["sample_variant"].items() if k != "agi_record_offset"}
        key = json.dumps([observation, item["match_provenance"]], sort_keys=True)
        calls[key] = item
    if len(calls) == 1 and not issues and not multiple_samples:
        return sample, provenance

    # Stable ties, including different QUAL, FORMAT or source annotations.
    ordered = [calls[key] for key in sorted(calls)]
    ordered.sort(key=_call_preference)
    samples = [item["sample_variant"] for item in ordered]
    identities = {(row.get("sample_index"), row.get("sample_name")) for row in samples}
    if multiple_samples or len(identities) > 1:
        state = "multiple_samples"
    elif "conflicting_genotypes" in issues or not _compatible_calls(samples):
        state = "discordant"
    elif issues:
        state = "unresolved"
    else:
        state = "concordant"

    if issues and state != "multiple_samples":
        provenance["locus_issues"] = issues
    provenance["sample_call_state"] = state
    provenance["sample_calls"] = [_call_summary(item, multiple_samples=state == "multiple_samples") for item in ordered]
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


def _source_alts(sample: Record) -> tuple[str, ...]:
    raw = sample.get("agi_record_alt") or sample.get("source_record_alt") or sample.get("alt")
    return tuple(str(raw).split(",")) if raw else ()


def sample_identifiers(sample: Record) -> Record:
    """Preserve a VCF label without assuming every ID is a dbSNP accession."""
    fields: Record = {}
    label = sample.get("id")
    if label and label != ".":
        rsids = {v for v in str(label).split(";") if is_rsid(v)}
        if len(rsids) == 1:
            fields["rsid"] = next(iter(rsids))
        if fields.get("rsid") != label:
            fields["sample_record_id"] = label
    alts = _source_alts(sample)
    if sample.get("genotype") and len(alts) > 1:
        fields["genotype_alts"] = list(alts)
    return fields


def _compatible_calls(samples: list[Record]) -> bool:
    # The index already checks shared phase sets and observations outside
    # this allele join. Retain its veto above. Within the join, a zero on a
    # split row need not mean reference at a different alternate.
    calls = [AnchorCall(_observed_copies(s), s.get("ref"), _source_alts(s), None) for s in samples]
    if len({tuple(sorted(c.bases)) for c in calls}) == 1:
        return True
    return all(c.bases and c.ref and c.alts for c in calls) and reconcile_calls(calls) is not None


def _call_preference(item: Record) -> tuple:
    sample = item["sample_variant"]
    record = {
        **sample,
        "filter": sample.get("filter") or ".",
        "sample": {"FT": sample.get("genotype_filter")},
        "alts": _source_alts(sample),
        "depth": _optional_int_value(sample.get("depth")),
        "genotype_quality": _optional_int_value(sample.get("genotype_quality")),
    }
    return call_sort_key(record, min_depth=DEPTH.value(), min_genotype_quality=GQ.value())


def _call_summary(item: Record, *, multiple_samples: bool) -> Record:
    sample = item["sample_variant"]
    summary = {key: sample[key] for key in (
        "sample_index", "id", "genotype", "depth", "genotype_quality", "filter", "genotype_filter", "qual",
        "record_kind", "agi_record_alt", "source_record_alt",
    ) if sample.get(key) is not None}
    summary["match_basis"] = match_basis_from_record(item)
    if multiple_samples:
        if "sample_index" in summary:
            summary["sample_index"] = int(summary["sample_index"])
        if issue := item["match_provenance"].get("locus_issue"):
            summary["locus_issue"] = issue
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
