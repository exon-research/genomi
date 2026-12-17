"""Offline CFTR TG/poly-T research candidates from complete paired observations.

Each quality window reuses the same fragments. Their rankings are sensitivity
checks, never additional votes, a genotype probability or a claim of phase.
"""

from collections import Counter, defaultdict
import json

from ..runtime.parameters.observations import COMBINED_FRACTION, COMPARE, TRACT_FRACTION, TRACT_PAIRS
from ..runtime.parameters.sensitivity import REPEAT_PROFILES, use_thresholds
from . import genome_tracks, read_capture
from .paired_windows import WIDTH
from .repeat_windows import CFTR_LEFT, Repeat, _PATTERN, _REFERENCE

_WINDOWS = {"full": None, "boundary_5": 5, "boundary_1": 1}
# Conservative research triage criteria. No calibrated error model is assumed.
def _criteria():
    return {
        "min_pairs_per_tract": TRACT_PAIRS.value(),
        "min_fraction_per_tract": TRACT_FRACTION.value(),
        "min_combined_fraction": COMBINED_FRACTION.value(),
        "require_separate_forward_and_reverse_pairs": True,
    }


def _reference_member(db, member):
    tracks = [t for t in genome_tracks.summaries(db) if t["state"] == "observed"]
    if not tracks:
        return None
    if any(t["member"] == member for t in tracks):
        return member
    # A verified FASTQ pair may share its existing alignment's reference.
    # Only matched reference bases are reused. All votes come from the pair.
    if not db.execute("select 1 from sqlite_master where name='metadata'").fetchone():
        return None
    row = db.execute("select value from metadata where key='members'").fetchone()
    if not row:
        return None
    members = json.loads(row[0])
    comparison = next(
        (m.get("read_comparison", {}) for m in members if m["member"] == member), {}
    )
    if comparison.get("relationship") in ("same_reads", "verified_subset"):
        owner = comparison["member"]
        for track in tracks:
            if track["member"] == owner or owner in track.get("shared_members", ()):
                return track["member"]
    return None


def _target(db, member, row):
    chrom = row["chrom"]
    start, end = row["pos"] - CFTR_LEFT, row["end"] + WIDTH
    bases = bytearray()
    # A stored reference block is usable even where its read depth is zero.
    for block in db.execute(
        "select * from agi_genome_blocks where member=? and chrom=? and pos between ? and ? order by pos",
        (member, chrom, max(1, start - genome_tracks.BLOCK + 1), end),
    ):
        ref, _ = genome_tracks.decode(*block)
        left, right = max(start, block[2]), min(end, block[3])
        if left != start + len(bases):
            return None
        bases.extend(ref[left - block[2] : right - block[2] + 1])
    if (
        len(bases) != end - start + 1
        or bases[CFTR_LEFT:-WIDTH] != _REFERENCE
        or not set(bases) <= set(b"ACGT")
    ):
        return None
    return Repeat(
        "CFTR",
        chrom,
        row["pos"],
        _REFERENCE,
        left=bytes(bases[:CFTR_LEFT]),
        right=bytes(bases[-WIDTH:]),
        state="ready",
    )


def _window(name, observations, threshold):
    flank = _WINDOWS[name]
    votes = defaultdict(Counter)
    discordant = weak = other = 0
    for hits in observations:
        seen = defaultdict(set)
        for _, strand, tract, scores in hits:
            quality = (
                scores
                if flank is None
                else scores[CFTR_LEFT - flank : CFTR_LEFT + len(tract) + flank]
            )
            if min(quality) >= threshold + 33:
                seen[tract].add(strand)
        if not seen:
            weak += 1
        elif len(seen) > 1:
            discordant += 1
        else:
            tract, strands = next(iter(seen.items()))
            match = _PATTERN.fullmatch(tract)
            if match:
                direction = (
                    "both"
                    if len(strands) == 2
                    else ("forward" if 0 in strands else "reverse")
                )
                votes[len(match[1]) // 2, len(match[2])][direction] += 1
            else:
                other += 1
    tracts = [
        dict(
            tg=tg,
            poly_t=t,
            pairs=count.total(),
            forward_only_pairs=count["forward"],
            reverse_only_pairs=count["reverse"],
            both_orientations_pairs=count["both"],
        )
        for (tg, t), count in votes.items()
    ]
    tracts.sort(key=lambda r: (-r["pairs"], r["tg"], r["poly_t"]))
    return dict(
        quality_window=name,
        tracts=tracts,
        discordant_pairs=discordant,
        low_quality_pairs=weak,
        other_pairs=other,
    )


def _rank(window):
    rows = window["tracts"]
    if window["discordant_pairs"] or window["other_pairs"]:
        return "conflicting_or_interrupted_tracts"
    if len(rows) < 2:
        return "insufficient_distinct_tracts"
    if len(rows) > 2 and rows[1]["pairs"] == rows[2]["pairs"]:
        return "ambiguous_second_tract"
    total = sum(t["pairs"] for t in rows)
    if (
        rows[1]["pairs"] < TRACT_PAIRS.value()
        or rows[1]["pairs"] < total * TRACT_FRACTION.value()
        or sum(t["pairs"] for t in rows[:2])
        < total * COMBINED_FRACTION.value()
    ):
        return "insufficient_pair_support"
    if any(
        not t["forward_only_pairs"] or not t["reverse_only_pairs"] for t in rows[:2]
    ):
        return "insufficient_directional_support"
    return {(t["tg"], t["poly_t"]) for t in rows[:2]}


def review(db, panel):
    """Replay the entire anchor independently of a caller's display limit."""
    row = panel["repeat"]
    if row["state"] not in ("observed", "no_informative_pair"):
        return {"state": "unresolved", "reason": row["state"]}
    member = panel["member"]
    track = _reference_member(db, member)
    if track is None:
        return {"state": "unresolved", "reason": "missing_reference_track"}
    target = _target(db, track, row)
    if not target:
        return {
            "state": "unresolved",
            "reason": "missing_or_inconsistent_reference_window",
        }
    observations = []
    sequences = set()
    ambiguous = duplicates = 0
    for (payload,) in db.execute(
        "select payload from agi_read_pairs where member=? and chrom=? and pos=? order by fragment",
        (member, row["chrom"], row["pos"]),
    ):
        record = read_capture._decode(payload)
        pair = tuple(
            record[key].encode() for key in ("r1", "r1_quality", "r2", "r2_quality")
        )
        hits = list(target.spanning_reads(pair))
        if not hits:
            continue  # Another retained allele can share the repeat anchor.
        key = tuple(sorted((pair[0].upper(), pair[2].upper())))
        duplicates += key in sequences
        sequences.add(key)
        ambiguous += len(hits) > len({hit[0] for hit in hits})
        observations.append(hits)
    threshold = panel["min_allele_and_boundary_phred"]
    windows = [_window(name, observations, threshold) for name in _WINDOWS]
    result = dict(
        state="unresolved",
        reference_member=track,
        spanning_pairs=len(observations),
        min_phred=threshold,
        duplicate_sequence_pairs=duplicates,
        ambiguous_placement_pairs=ambiguous,
        criteria=_criteria(),
        windows=windows,
    )
    # Omitted links elsewhere in this panel do not invalidate a complete locus.
    original = {(t["tg"], t["poly_t"]): t["pairs"] for t in row["tracts"]}
    replay = {(t["tg"], t["poly_t"]): t["pairs"] for t in windows[0]["tracts"]}
    if original != replay or any(
        row[k] != windows[0][k]
        for k in ("discordant_pairs", "other_pairs", "low_quality_pairs")
    ):
        return dict(result, reason="incomplete_repeat_replay")
    if duplicates or ambiguous:
        return dict(result, reason="duplicate_or_ambiguous_fragments")
    result.update(_decision(windows))
    if COMPARE.value():
        profiles = []
        for name, thresholds in REPEAT_PROFILES.items():
            with use_thresholds(thresholds):
                profiles.append(dict(name=name, thresholds=dict(thresholds), **_decision(windows)))
        result["sensitivity"] = {
            "profiles": profiles,
            "changes": [r["name"] for r in profiles[1:]
                        if (r["state"], r.get("candidate_pair")) !=
                        (profiles[0]["state"], profiles[0].get("candidate_pair"))],
        }
    return result


def _decision(windows):
    rankings = [_rank(window) for window in windows]
    for rank in rankings:
        if isinstance(rank, str):
            return dict(state="unresolved", reason=rank)
    if not all(rank == rankings[0] for rank in rankings):
        return dict(state="unresolved", reason="window_dependent_pair")
    return dict(
        state="candidate_pair",
        candidate_pair=[
            {"tg": t["tg"], "poly_t": t["poly_t"]} for t in windows[0]["tracts"][:2]
        ],
    )
