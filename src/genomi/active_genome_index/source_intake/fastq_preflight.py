"""Reject clearly discordant FASTQ before alignment. Never certify identity from a prefix."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

import pysam

from ..alignment_reference import local_file
from .sample_identity import SampleEvidence, Site

_FLANK = 21
_WIDTH = _FLANK * 2 + 1
_MAX_BASES = 200_000_000
_MAX_PAIRS = 1_000_000
_MIN_SITES = 128
_COMPLEMENT = str.maketrans("ACGT", "TGCA")


@dataclass(frozen=True, repr=False)
class _Probe:
    site: Site
    suffix: str
    reference: str
    alternate: str


def _panel(fasta, evidence):
    # A missing haplotype at a heterozygous SNP can be caused by a change
    # in the flanks. Only screen sites where both copies predict the same
    # *alternate* base. A single read cannot prove a diploid genotype.
    sites = {}
    for member in evidence:
        for site, gt in member.fingerprint.items():
            if sites.setdefault(site, gt) != gt:
                sites[site] = ""
    contigs = set(fasta.references)
    probes = {}
    for site, gt in sorted(sites.items()):
        chrom, pos = site
        if len(gt) != 2 or gt[0] != gt[1] or gt[0] not in "ACGT" or pos <= _FLANK:
            continue
        name = chrom if chrom in contigs else "chr" + chrom
        if name not in contigs:
            continue
        window = fasta.fetch(name, pos - _FLANK - 1, pos + _FLANK).upper()
        if len(window) != _WIDTH or set(window) != set("ACGT") or window[_FLANK] == gt[0]:
            continue
        for sequence, alt in ((window, gt[0]), (window.translate(_COMPLEMENT)[::-1], gt[0].translate(_COMPLEMENT))):
            prefix = sequence[:_FLANK]
            if prefix in probes:
                probes[prefix] = None
            else:
                probes[prefix] = _Probe(site, sequence[-_FLANK:], sequence[_FLANK], alt)
    # If either orientation is ambiguous the uniqueness scan cannot see
    # every copy of this marker. Drop both orientations in that case.
    orientations = Counter(p.site for p in probes.values() if p is not None)
    return {k: p for k, p in probes.items() if p is not None and orientations[p.site] == 2}


def _sample(path, mate, panel):
    # A site votes at most once, even for overlapping mates and optical
    # duplicates. Mixed or non-biallelic observations are inconclusive.
    matches, conflicts = set(), set()
    bases = 0
    with pysam.FastxFile(str(local_file(path))) as left, pysam.FastxFile(str(local_file(mate))) as right:
        for pair in islice(zip(left, right), _MAX_PAIRS):
            if bases + sum(len(read.sequence) for read in pair) > _MAX_BASES:
                break
            if pair[0].name.removesuffix("/1") != pair[1].name.removesuffix("/2"):
                return set(), set()
            for read in pair:
                seq = read.sequence.upper()
                quality = read.quality
                if not quality or len(quality) != len(seq):
                    return set(), set()
                bases += len(seq)
                for start in range(len(seq) - _WIDTH + 1):
                    hit = panel.get(seq[start:start + _FLANK])
                    if hit is None or not seq.startswith(hit.suffix, start + _FLANK + 1):
                        continue
                    center = start + _FLANK
                    if quality[center] < "?":  # Q30
                        continue
                    if seq[center] != hit.reference:
                        matches.add(hit.site)
                    if seq[center] != hit.alternate:
                        conflicts.add(hit.site)
    return matches - conflicts, conflicts - matches


def _unique_conflicts(fasta, panel, conflicts):
    """Verify both flanks against the entire local reference only on suspected mismatch."""
    import numpy as np

    probes = {prefix: p for prefix, p in panel.items() if p.site in conflicts}
    # A sliding eight-byte hash is a cheap prefilter. A bucket collision
    # never counts as a match: both full 21-base flanks are checked below.
    occupied = np.zeros(65536, dtype=bool)
    scale = 11400714819323198485
    for prefix in probes:
        occupied[((int.from_bytes(prefix[:8].encode(), "little") * scale) >> 48) & 65535] = True
    hits = Counter()
    chunk = 1 << 20
    for name, size in zip(fasta.references, fasta.lengths, strict=True):
        for start in range(0, size - _WIDTH + 1, chunk):
            seq = fasta.fetch(name, start, min(size, start + chunk + _WIDTH - 1)).upper()
            words = np.ndarray((len(seq) - _WIDTH + 1,), dtype="<u8", buffer=seq.encode(), strides=(1,))
            for offset in np.flatnonzero(occupied[(words * np.uint64(scale)) >> 48]):
                index = int(offset)
                hit = probes.get(seq[index:index + _FLANK])
                if hit is not None and seq.startswith(hit.suffix, index + _FLANK + 1):
                    hits[hit.site] += 1
    return {site for site, count in hits.items() if count == 1}


def _strong_conflict(matches, conflicts):
    # Require a geographically dispersed, large contradiction. This is
    # deliberately stricter than the final check on fully called genotypes.
    total = len(matches) + len(conflicts)
    return (total >= _MIN_SITES and len(conflicts) * 5 >= total
            and len({chrom for chrom, _ in conflicts}) >= 3
            and len({(chrom, pos // 1_000_000) for chrom, pos in conflicts}) >= 20)


def preflight_fastq(path: Path, mate: Path, reference: Path, evidence: list[SampleEvidence]) -> None:
    """Abstain on sparse, ambiguous or unavailable evidence. Always run full intake afterwards."""
    if sum(len(m.fingerprint) for m in evidence) < _MIN_SITES:
        return
    reference = local_file(reference)
    fai = Path(f"{reference}.fai")
    if not fai.is_file() or fai.stat().st_mtime_ns < reference.stat().st_mtime_ns:
        return
    with pysam.FastaFile(str(reference)) as fasta:
        panel = _panel(fasta, evidence)
        if len({p.site for p in panel.values()}) < _MIN_SITES:
            return
        try:
            matches, conflicts = _sample(path, mate, panel)
        except (OSError, ValueError):
            # Full pair validation owns malformed-input errors.
            return
        if _strong_conflict(matches, conflicts):
            unique = _unique_conflicts(fasta, panel, conflicts)
            if _strong_conflict(matches, unique):
                raise ValueError("sample_fingerprint_mismatch")
