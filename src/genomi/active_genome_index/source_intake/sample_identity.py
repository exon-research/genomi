"""Check specimen identity before a group of genome sources can be combined."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from itertools import combinations
import re

from ..observations import observed_alleles_from_record
from ..reader import ActiveGenomeIndexReader
from ..record_kinds import RECORD_KIND_ARRAY_CALL, RECORD_KIND_REFERENCE_BLOCK, RECORD_KIND_VARIANT_CALL
from ..site_calls import SITE_CALLED

Site = tuple[str, int]
Fingerprint = dict[Site, str]
_AUTOSOMES = frozenset(str(i) for i in range(1, 23))
_BASES = frozenset("ACGT")
_STRUCTURAL = {"copy_number", "structural"}
_PLACEHOLDERS = {
    "", ".", "-", "na", "n/a", "none", "null", "unknown", "anonymous", "unnamed",
    "sample", "patient", "individual", "proband", "normal", "tumor", "default",
    "23andme", "ancestrydna", "myheritage", "livingdna", "ftdna",
}


@dataclass(frozen=True, repr=False)
class SampleEvidence:
    sample_id: str | None
    role: str
    fingerprint: Fingerprint = field(default_factory=dict)
    # Only a specimen-specific association established by the intake layer.
    # A shared directory, filename prefix or provider name cannot establish it.
    delivery_id: str | None = None


def fingerprint_from_agi(reader: ActiveGenomeIndexReader) -> Fingerprint:
    """Use high-quality SNP calls and known reference bases at block anchors.

    The same position selection applies across platforms, independent of the
    alleles seen. A block's first REF does not identify its interior bases.
    """
    reader.for_personal_evidence()
    if not reader.complete:
        raise ValueError("sample_identity_incomplete_index")
    candidates: Fingerprint = {}
    ambiguous: set[Site] = set()
    with reader.connect() as connection:
        large = connection.execute("select 1 from records limit 1 offset 65536").fetchone()
        # Thin whole-genome sources by the same coordinate hash. Small sources
        # retain every site, including any coordinate selected in a larger file.
        where = "where (pos * 2654435761 & 4294967295) < 33554432" if large else ""
        for row in connection.execute(
            f"select chrom, pos, record_kind, ref, observed_alleles from records {where}"
        ):
            chrom = row["chrom"].removeprefix("chr")
            if chrom not in _AUTOSOMES or row["pos"] < 1:
                continue
            key = (chrom, row["pos"])
            if row["record_kind"] in (RECORD_KIND_REFERENCE_BLOCK, RECORD_KIND_VARIANT_CALL):
                if row["ref"].upper() not in _BASES:
                    ambiguous.add(key)
                    continue
            elif row["record_kind"] != RECORD_KIND_ARRAY_CALL:
                ambiguous.add(key)
                continue
            bases = observed_alleles_from_record(dict(row))
            if len(bases) not in (1, 2) or not _BASES.issuperset(bases):
                ambiguous.add(key)
                continue
            genotype = "".join(sorted(bases))
            if candidates.setdefault(key, genotype) != genotype:
                ambiguous.add(key)
    sites = [site for site in candidates if site not in ambiguous]
    # Reuse the same quality, overlapping deletion, array and provider rules
    # used by the secondary-findings screen.
    return {
        site: candidates[site]
        for site, call in zip(sites, reader.classify_site_calls(sites), strict=True)
        if call["state"] == SITE_CALLED
    }


def portable_label(label: str | None) -> str | None:
    if label and ("/" in label or "\\" in label):
        return "sample-" + hashlib.sha256(label.encode()).hexdigest()
    return label


def _identifier(value: str | None) -> str | None:
    label = (value or "").strip()
    return None if label.casefold() in _PLACEHOLDERS else portable_label(label)


def _same_specimen(left: SampleEvidence, right: SampleEvidence) -> bool:
    label = _identifier(left.sample_id)
    if label and label == _identifier(right.sample_id) and not re.fullmatch(
        r"(sample|patient|individual|s)[_ -]?\d+", label, re.I
    ):
        return True
    delivery = _identifier(left.delivery_id)
    return bool(delivery and delivery == _identifier(right.delivery_id))


def _compare(left: Fingerprint, right: Fingerprint) -> tuple[int, int, bool]:
    shared = left.keys() & right.keys()
    differences = heterozygotes = homozygotes = 0
    regions = set()
    for site in shared:
        a, b = left[site], right[site]
        if a != b:
            differences += 1
        elif len(a) == 2:
            regions.add((site[0], site[1] // 1_000_000))
            if a[0] == a[1]:
                homozygotes += 1
            else:
                heterozygotes += 1
    # An abundance of invariant reference genotypes must not drown out
    # disagreement at variable sites. These are conservative intake gates,
    # not a population-calibrated identity probability.
    if differences * 50 > len(shared) or differences * 10 > heterozygotes + differences:
        raise ValueError("sample_fingerprint_mismatch")
    sufficient = (
        len(shared) >= 100 and len(regions) >= 20 and len({chrom for chrom, _ in regions}) >= 3
        and heterozygotes >= 20 and homozygotes >= 20
    )
    return len(shared), differences, sufficient


def validate_samples(
    samples: list[SampleEvidence], *, confirmed: bool = False, prior_count: int = 0,
) -> dict[str, int]:
    """Check all pairs, including supplementary-to-supplementary comparisons."""
    if len(samples) < 2:
        raise ValueError("sample_identity_requires_multiple_sources")
    if len({label for item in samples if (label := _identifier(item.sample_id))}) > 1:
        raise ValueError("sample_id_mismatch")
    stats = {
        "sample_count": len(samples),
        "comparison_count": 0,
        "compared_site_count": 0,
        "discordant_site_count": 0,
        "confirmation_required_pair_count": 0,
    }
    # A verified snapshot already admitted its own members. All new pairs,
    # including new vs. each stored fingerprint, must independently qualify.
    verified = set(range(prior_count))
    for i, j in combinations(range(len(samples)), 2):
        if j < prior_count:
            continue
        left, right = samples[i], samples[j]
        count, differences, sufficient = _compare(left.fingerprint, right.fingerprint)
        stats["comparison_count"] += 1
        stats["compared_site_count"] += count
        stats["discordant_site_count"] += differences
        if not sufficient:
            stats["confirmation_required_pair_count"] += 1
        if sufficient or _same_specimen(left, right):
            if left.role not in _STRUCTURAL:
                verified.add(j)
            if right.role not in _STRUCTURAL:
                verified.add(i)
    if prior_count:
        stats["prior_sample_count"] = prior_count
    if any(item.role in _STRUCTURAL and i not in verified for i, item in enumerate(samples)):
        raise ValueError("sample_identity_unverified")
    if stats["confirmation_required_pair_count"] and confirmed is not True:
        raise ValueError("sample_identity_confirmation_required")
    return stats
