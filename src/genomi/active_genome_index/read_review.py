"""Read-only review of declared alleles. Exact windows cannot establish a clinical genotype."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import pysam

from . import paired_windows as windows
from .alignment_reference import local_file
from .paired_windows import WIDTH, reverse

_MAX_ALLELE = 30
_MIN_PHRED = 30
_BASES = frozenset(b"ACGT")


@dataclass(frozen=True, repr=False)
class Window:
    left: bytes
    ref: bytes
    alt: bytes
    right: bytes


def _window(fasta, names, site, ref=None, alt=None):
    chrom, pos = site
    contigs = names.get(chrom.removeprefix("chr"), [])
    if len(contigs) != 1:
        return "missing_or_ambiguous_contig"
    if ref is not None and (not ref or not alt or max(len(ref), len(alt)) > _MAX_ALLELE
                            or not set(ref + alt) <= set("ACGT") or ref == alt):
        return "unsupported_allele"
    width = len(ref) if ref else 1
    if pos <= WIDTH:
        return "incomplete_flanks"
    seq = fasta.fetch(contigs[0], pos-1-WIDTH, pos-1+width+WIDTH).upper().encode()
    if len(seq) != width + 2*WIDTH or not set(seq) <= _BASES:
        return "incomplete_flanks"
    center = seq[WIDTH:-WIDTH]
    if ref and ref.encode() != center:
        return "reference_mismatch"
    if alt:
        other = seq[:WIDTH] + alt.encode() + seq[-WIDTH:]
        short, long = sorted((seq, other), key=len)
        if short in long or reverse(short) in long:
            return "ambiguous_allele_window"
    return Window(seq[:WIDTH], center, alt.encode() if alt else b"", seq[-WIDTH:])


def _panel(fasta, targets, controls, repeat=None):
    names = defaultdict(list)
    for name in fasta.references:
        names[name.removeprefix("chr")].append(name)
    probes = {a: _window(fasta, names, a[:2], *a[2:]) for a in targets}
    probes.update({s: _window(fasta, names, s) for s in controls})
    flanks = {k for w in probes.values() if isinstance(w, Window) for k in (w.left, w.right)}
    if repeat and repeat.seed:
        flanks.add(repeat.seed)
    valid = windows.unique_flanks(fasta, flanks)
    if repeat and repeat.seed and repeat.seed not in valid:
        repeat.state = "nonunique_flank"
    panel = defaultdict(list)
    rejected = {}
    for key, w in probes.items():
        if isinstance(w, str):
            rejected[key] = w
        elif w.left not in valid or w.right not in valid:
            rejected[key] = "nonunique_flank"
        else:
            panel[w.left].append((key, w))
    return dict(panel), rejected


def _observe(seq, quality, panel, observations):
    for i in range(len(seq) - 2 * WIDTH):
        j = i + WIDTH
        candidates = panel.get(seq[i:j])
        if not candidates:
            continue
        for key, w in candidates:
            for size in {len(w.ref), len(w.alt)} - {0}:
                end = j + size
                if not seq.startswith(w.right, end):
                    continue
                center = seq[j:end]
                if not set(center) <= _BASES or min(quality[j-1:end+1]) < 33 + _MIN_PHRED:
                    continue
                observations[key].add(center)


def _tally(paths, panel, capture=None):
    counts = defaultdict(Counter)
    ambiguous = Counter()

    def consume(pair):
        observations = defaultdict(set)
        for seq, qual in (pair[:2], pair[2:]):
            seq = seq.upper()
            _observe(seq, qual, panel, observations)
            _observe(reverse(seq), qual[::-1], panel, observations)
        if capture:
            sites = {key[:2] for key in observations if len(key) == 4}
            if capture.repeat.observe(pair, _MIN_PHRED):
                sites.add(("7", capture.repeat.start))
            if sites:
                capture.retain(sites, pair)
        for key, seen in observations.items():
            if len(seen) == 1:
                counts[key][seen.pop().decode()] += 1
            else:
                ambiguous[key] += 1

    seeds = set(panel)
    if capture and capture.repeat.state == "ready":
        seeds.add(capture.repeat.seed)
    total = windows.stream(paths, seeds, consume)
    return counts, ambiguous, total


def review(reader, targets, paths, reference, *, capture=None, verified_alignment=False):
    """Collect one vote per pair and allele. Check identity before releasing any counts."""
    from . import read_controls

    paths = windows.local_pair(paths)
    reference = local_file(Path(reference))
    fai = local_file(Path(str(reference) + ".fai"))
    checked = [windows.file_key(p.stat()) for p in (reference, fai, *paths)]
    controls = {} if verified_alignment else read_controls.controls(reader, {(c.removeprefix("chr"), p) for c, p, _, _ in targets})
    with pysam.FastaFile(str(reference)) as fasta:
        repeat = None
        if capture:
            from .repeat_windows import prepare
            repeat = capture.repeat = prepare(fasta, reader.genome_build)
        panel, rejected = _panel(fasta, targets, controls, repeat)
    if not verified_alignment and sum(site not in rejected for site in controls) < 100:
        raise ValueError("insufficient_identity_markers")
    counts, ambiguous, total = _tally(paths, panel, capture)
    if checked != [windows.file_key(p.stat()) for p in (reference, fai, *paths)]:
        raise ValueError("review_input_changed")
    identity = ({"relationship": "verified_alignment"} if verified_alignment else
                read_controls.verify(controls, counts, ambiguous, verified=capture.fingerprint if capture else None))
    reader.ensure_ready()
    reader.for_personal_evidence()
    rows = {}
    for allele in targets:
        if allele in rejected:
            rows[allele] = {
                "state": rejected[allele], "reference_pairs": None, "alternate_pairs": None,
                "other_pairs": None, "ambiguous_pairs": None,
            }
            continue
        _, _, ref, alt = allele
        tally = counts[allele]
        rows[allele] = {
            "state": "observed" if tally else "no_informative_pair",
            "reference_pairs": tally[ref],
            "alternate_pairs": tally[alt],
            "other_pairs": sum(tally.values()) - tally[ref] - tally[alt],
            "ambiguous_pairs": ambiguous[allele],
        }
    return {
        "method": "exact_unique_flanks", "flank_bases": WIDTH, "max_allele_bases": _MAX_ALLELE,
        "min_allele_and_boundary_phred": _MIN_PHRED, "read_pair_count": total,
        "identity_check": identity, "agi_snapshot_id": reader.verified_snapshot_id,
    }, rows
