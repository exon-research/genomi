"""Independent synthetic checks for retained CFTR evidence and abstention."""

from contextlib import closing
import json
import sqlite3

import numpy as np
import pytest

from genomi.active_genome_index import (
    genome_tracks,
    read_capture,
    repeat_review,
    repeat_windows,
)
from genomi.active_genome_index.paired_windows import reverse


LEFT = b"TACGAGAGCGATCGAACATCGACTATGA"
RIGHT = b"AGTATGAGTTACGGTGTACGA"
A = b"TG" * 11 + b"T" * 7
B = b"TG" * 12 + b"T" * 5
C = b"TG" * 10 + b"T" * 7


def make_pair(index, tract, *, opposite=False, other=None, weak=False):
    seq = b"A" * index + LEFT + tract + RIGHT
    qual = bytearray(b"I" * len(seq))
    if weak:
        qual[index] = 33
    if opposite:
        seq, qual = reverse(seq), qual[::-1]
    mate = reverse(LEFT + other + RIGHT) if other else b"C" * len(seq)
    return seq, bytes(qual), mate, b"I" * len(mate)


def balanced():
    return [make_pair(i, t, opposite=i % 2) for i, t in enumerate([A] * 4 + [B] * 4)]


def replay(pairs, *, cap=None, owner=1, with_track=True):
    with closing(sqlite3.connect(":memory:")) as db:
        target = repeat_windows.Repeat(
            "CFTR", "7", 29, A, left=LEFT, right=RIGHT, state="ready"
        )
        capture = read_capture.Capture(db, 1)
        for i, pair in enumerate(pairs):
            assert target.observe(pair, 30)
            if cap is None or i < cap:
                capture.retain({("7", 29)}, pair)
        panel = {
            "member": 1,
            "repeat": target.result(),
            "min_allele_and_boundary_phred": 30,
        }
        if with_track:
            genome_tracks.initialize(db)
            db.execute(
                "insert into agi_genome_tracks values (?,?)",
                (owner, json.dumps({"state": "observed"})),
            )
            ref = LEFT + A + RIGHT
            db.execute(
                "insert into agi_genome_blocks values(?,?,?,?,?)",
                genome_tracks.encode(
                    owner, "7", 1, ref, np.zeros((16, len(ref)), np.uint8)
                ),
            )
            if owner != 1:
                db.execute("create table metadata (key text, value text)")
                members = [
                    {
                        "member": 1,
                        "read_comparison": {
                            "relationship": "same_reads",
                            "member": owner,
                        },
                    }
                ]
                db.execute(
                    "insert into metadata values ('members',?)", (json.dumps(members),)
                )
        return repeat_review.review(db, panel)


@pytest.mark.parametrize(
    "pairs,reason",
    [
        (balanced() + [make_pair(0, A)], "duplicate_or_ambiguous_fragments"),
        (balanced() + [make_pair(9, A, other=B)], "conflicting_or_interrupted_tracts"),
        (balanced() + [make_pair(9, A + b"C")], "conflicting_or_interrupted_tracts"),
        (
            balanced() + [make_pair(i, C, opposite=i % 2) for i in range(8, 12)],
            "ambiguous_second_tract",
        ),
        (
            [make_pair(i, t) for i, t in enumerate([A] * 4 + [B] * 4)],
            "insufficient_directional_support",
        ),
        (balanced()[:4], "insufficient_distinct_tracts"),
        (balanced()[:6], "insufficient_pair_support"),
        (
            balanced() + [make_pair(i, C, weak=True) for i in range(8, 12)],
            "ambiguous_second_tract",
        ),
    ],
)
def test_abstention(pairs, reason):
    result = replay(pairs)
    assert (result["state"], result["reason"]) == ("unresolved", reason)


def test_overlapping_mates_share_one_vote_and_alignment_shares_only_reference():
    result = replay(balanced() + [make_pair(9, A, other=A)], owner=0)
    assert result["state"] == "candidate_pair"
    assert result["reference_member"] == 0
    assert result["spanning_pairs"] == 9
    for window in result["windows"]:
        leading = window["tracts"][0]
        assert leading["pairs"] == 5
        assert leading["forward_only_pairs"] == leading["reverse_only_pairs"] == 2
        assert leading["both_orientations_pairs"] == 1


def test_missing_or_capped_evidence_abstains_even_if_example_subset_looks_balanced():
    assert replay(balanced(), with_track=False)["reason"] == "missing_reference_track"
    result = replay(balanced() + [make_pair(10, A, other=B)], cap=8)
    assert (result["state"], result["reason"]) == (
        "unresolved",
        "incomplete_repeat_replay",
    )


def test_rank_changes_across_windows_block_inference():
    pairs = [make_pair(i, t, opposite=i % 2) for i, t in enumerate([A] * 5 + [B] * 3)]
    pairs += [make_pair(i, C, opposite=i % 2, weak=True) for i in range(8, 12)]
    report = replay(pairs)
    assert report["reason"] == "window_dependent_pair"
    assert [w["tracts"][1]["tg"] for w in report["windows"]] == [12, 10, 10]


def test_multiple_placements_in_single_read_cannot_vote_twice():
    fragment = make_pair(9, A + RIGHT + LEFT + A)
    report = replay(balanced() + [fragment])
    assert report["reason"] == "duplicate_or_ambiguous_fragments"
    assert report["ambiguous_placement_pairs"] == 1
    assert report["windows"][0]["tracts"][0]["pairs"] == 5
