"""Decode one VCF FORMAT column without consulting cohort-wide annotations."""

from __future__ import annotations

from functools import lru_cache
import re

from .allele_depths import depth_vector, measurement
from .observations import called_indices


def valid_format_key(key: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][0-9A-Za-z_.]*", key))


@lru_cache(maxsize=128)
def format_keys(fmt: str) -> tuple[str, ...]:
    """FORMAT layouts recur across large callsets. Cache keys only, never sample data."""
    keys = tuple(fmt.split(":"))
    if len(keys) != len(set(keys)):
        raise ValueError("VCF FORMAT keys must be unique")
    if fmt != "." and any(not valid_format_key(key) for key in keys):
        raise ValueError("VCF FORMAT contains a missing or invalid key")
    if "GT" in keys and keys[0] != "GT":
        raise ValueError("VCF FORMAT must place GT first when present")
    return keys


def _sample_parts(fmt: str, sample: str) -> tuple[tuple[str, ...], list[str]]:
    keys = format_keys(fmt)
    if fmt == "." and sample != ".":
        raise ValueError("VCF sample has data without FORMAT keys")
    values = sample.split(":")
    # Trailing missing data may be omitted. Extra fields have no key.
    if len(values) > len(keys):
        raise ValueError("VCF sample has more values than FORMAT keys")
    return keys, values


def genotype_tokens(fmt: str, line: str) -> list[str] | None:
    """Validate the selected sample fields and return only the GT text, if present."""
    keys = format_keys(fmt)
    fields = line.split("\t")
    if not all(fields):
        raise ValueError("Missing sample field.")
    if fmt == "GT" and ":" not in line:
        return fields
    if keys[0] == "GT":
        limit = len(keys)
        # The genotype must be first. Keep the extra-field check without
        # allocating a string for every trailing likelihood and annotation.
        calls = []
        for sample in fields:
            if sample.count(":") >= limit:
                raise ValueError("VCF sample has more values than FORMAT keys")
            calls.append(sample.partition(":")[0])
        return calls
    for raw in fields:
        _sample_parts(fmt, raw)
    return None


def parse_sample(format_field: str, sample_field: str) -> dict[str, str]:
    if not format_field or not sample_field:
        return {}
    keys, values = _sample_parts(format_field, sample_field)
    return {key: values[i] if i < len(values) else "" for i, key in enumerate(keys)}


def allele_cardinality(alt: str) -> int:
    return 1 if alt in ("", ".") else 2 + alt.count(",")


def sample_metrics(
    format_field: str,
    sample_field: str,
    *,
    allele_count: int | None = None,
) -> tuple[str | None, int | None, int | None]:
    """Derive measurements from one FORMAT column, even for single-sample exports.

    INFO statistics may still describe the original cohort after subsetting.
    """
    if not format_field or not sample_field:
        return None, None, None
    genotype = depth_field = quality_field = None
    allele_depths = phred_likelihoods = minimum_depth = None
    keys, values = _sample_parts(format_field, sample_field)
    for index, key in enumerate(keys):
        if index >= len(values):
            break
        value = values[index]
        if key == "GT":
            genotype = value
        elif key == "DP":
            depth_field = value
        elif key == "MIN_DP":
            minimum_depth = measurement(value)
        elif key == "GQ":
            quality_field = value
        elif key == "AD":
            allele_depths = value
        elif key == "PL":
            phred_likelihoods = value
    # A missing metric permits a derived value. A present malformed metric
    # is ambiguous and cannot be silently replaced with stronger evidence.
    depth = (
        _depth_from_allele_depths(allele_depths, allele_count)
        if depth_field in (None, ".") else measurement(depth_field)
    )
    # GATK MIN_DP is the minimum at any position within a reference block.
    if genotype and not genotype.strip("0/|"):
        if "MIN_DP" in keys:
            if depth == 0 or minimum_depth == 0:
                # Neither an omitted nor a malformed companion metric can
                # raise the minimum above a measured zero.
                depth = 0
            elif depth is not None and minimum_depth is not None:
                depth = min(depth, minimum_depth)
            elif depth_field in (None, "."):
                depth = minimum_depth
            else:
                depth = None
    genotype_quality = (
        _genotype_quality_from_likelihoods(genotype, phred_likelihoods, allele_count)
        if quality_field in (None, ".") else measurement(quality_field)
    )
    return genotype, depth, genotype_quality


def _depth_from_allele_depths(value: str | None, expected: int | None) -> int | None:
    depths = depth_vector(value, expected)
    return sum(depths) if depths is not None else None


def _genotype_quality_from_likelihoods(
    genotype: str | None, value: str | None, allele_count: int | None
) -> int | None:
    if not value or value == ".":
        return None
    alleles = called_indices(genotype or "", None)
    if not alleles or (allele_count is not None and max(alleles) >= allele_count):
        return None
    if len(alleles) == 1:
        called = alleles[0]
        expected = allele_count
    elif len(alleles) == 2:
        first, second = sorted(alleles)
        called = second * (second + 1) // 2 + first
        expected = None if allele_count is None else allele_count * (allele_count + 1) // 2
    else:
        return None
    likelihoods = depth_vector(value, expected)
    if not likelihoods or len(likelihoods) < 2 or called >= len(likelihoods):
        return None
    next_best = min(v for i, v in enumerate(likelihoods) if i != called)
    return max(0, next_best - likelihoods[called])
