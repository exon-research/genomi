"""Authenticate a read review against independent autosomal AGI controls."""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
import hashlib

from .observations import is_non_ref_placeholder
from .paired_windows import WIDTH
from .reader import ActiveGenomeIndexReader
from .record_kinds import RECORD_KIND_VARIANT_CALL
from .source_intake.sample_identity import Fingerprint, SampleEvidence, Site, fingerprint_from_agi, validate_samples

_BASES = frozenset("ACGT")
_PER_CLASS = 1000


def _spread(sites: list[Site]) -> list[Site]:
    """Visit one site per megabase before considering further sites in each bin."""
    sites.sort(key=lambda s: hashlib.sha256(f"{s[0]}:{s[1]}".encode()).digest())
    visits: Counter[Site] = Counter()

    def priority(site: Site) -> int:
        region = site[0], site[1] // 1_000_000
        visits[region] += 1
        return visits[region]

    return sorted(sites, key=priority)


def _snp(rows: list[dict], pos: int, gt: str) -> bool:
    if len(rows) != 1:
        return False
    row = rows[0]
    # The AGI fingerprint has already applied the provider-specific quality,
    # genotype and overlapping-call rules. Keep only explicit variant SNPs.
    alts = [base for base in row["alts"] if not is_non_ref_placeholder(base)]
    return (
        row["record_kind"] == RECORD_KIND_VARIANT_CALL
        and row["pos"] == row["end"] == pos
        and row["filter"] == "PASS"
        and row["ref"] in _BASES
        and len(alts) == 1 and alts[0] in _BASES and alts[0] != row["ref"]
        and alts[0] in gt
    )


def controls(reader: ActiveGenomeIndexReader, excluded: set[Site]) -> Fingerprint:
    """Select up to 1,000 heterozygous and 1,000 homozygous alternate SNPs."""
    targets = defaultdict(list)
    for chrom, pos in excluded:
        targets[chrom.removeprefix("chr")].append(pos)
    for positions in targets.values():
        positions.sort()

    fingerprint = fingerprint_from_agi(reader)
    groups = {True: [], False: []}
    for site, gt in fingerprint.items():
        chrom, pos = site
        positions = targets.get(chrom, ())
        index = bisect_left(positions, pos - 50)
        if index < len(positions) and positions[index] <= pos + 50:
            continue
        if len(gt) == 2:
            groups[gt[0] == gt[1]].append(site)

    panel: Fingerprint = {}
    for group in groups.values():
        sites = _spread(group)
        needed = _PER_CLASS
        for start in range(0, len(sites), _PER_CLASS):
            batch = sites[start:start + _PER_CLASS]
            # An additional change on one haplotype in either exact-match
            # flank can make a heterozygote look homozygous in the reads.
            intervals = [(chrom, max(1, pos - WIDTH), pos + WIDTH) for chrom, pos in batch]
            rows = reader.query_regions(intervals, variants_only=True, limit=2)
            masks = reader.event_masks_for_intervals(intervals)
            for site, records, reason in zip(batch, rows, masks, strict=True):
                if reason is None and _snp(records, site[1], fingerprint[site]):
                    panel[site] = fingerprint[site]
                    needed -= 1
                    if not needed:
                        break
            if not needed:
                break
    return panel


def verify(controls: Fingerprint, counts: dict[Site, Counter[str]],
           conflicts: Counter[Site] | None = None, *, verified=None) -> dict[str, int]:
    """Compare independently called, quality-filtered fragment counts to the AGI."""
    observed: Fingerprint = {}
    ambiguous = disputed = informative = 0
    homo_depth = homo_noise = third_bases = total = 0
    for site in controls:
        bases = counts.get(site, Counter())
        if any(base not in _BASES or type(n) is not int or n < 0 for base, n in bases.items()):
            raise ValueError("invalid_read_control_counts")
        depth = sum(bases.values())
        disagreement = conflicts.get(site, 0) if conflicts else 0
        disputed += disagreement
        informative += depth
        if disagreement * 10 > depth + disagreement and depth + disagreement >= 12:
            ambiguous += 1
            continue
        if depth < 12:
            continue
        (first, major), (second, minor) = Counter({b: bases.get(b, 0) for b in _BASES}).most_common(2)
        total += depth
        third_bases += depth - major - minor
        if major * 20 >= depth * 19:
            observed[site] = first * 2
            homo_depth += depth
            homo_noise += depth - major
        elif minor * 4 >= depth and (major + minor) * 20 >= depth * 19:
            observed[site] = "".join(sorted((first, second)))
        else:
            ambiguous += 1

    # Do not hide mixtures by discarding ambiguous sites, or by rounding
    # consistent low-level contamination to a homozygous genotype.
    if (ambiguous * 10 > len(observed) + ambiguous or homo_noise * 100 > homo_depth
            or third_bases * 100 > total or disputed * 100 > informative + disputed):
        raise ValueError("mixed_read_controls")
    try:
        stats = validate_samples([
            SampleEvidence(None, "small_calls", controls),
            SampleEvidence(None, "reads_1", observed),
        ])
    except ValueError as exc:
        if str(exc) == "sample_identity_confirmation_required":
            raise ValueError("insufficient_read_controls") from exc
        raise
    if verified is not None:
        verified.update(observed)
    return {
        **stats,
        "control_site_count": len(controls),
        "conflicting_control_pairs": disputed,
        "ambiguous_site_count": ambiguous,
        "insufficient_depth_site_count": len(controls) - len(observed) - ambiguous,
        "heterozygous_site_count": sum(gt[0] != gt[1] for gt in observed.values()),
    }
