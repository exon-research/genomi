"""Boundaries for offline assessment of primary observations."""
from contextlib import closing
import json
import sqlite3
import zlib

import numpy as np
import pytest

from genomi.active_genome_index import genome_tracks, read_capture
from genomi.active_genome_index.retained_assessment import assess_observations
from genomi.active_genome_index.retained_review import _projection, track_review
from genomi.active_genome_index.retained_windows import ProjectedWindow


def _point(pos, ref="C"):
    return genome_tracks._point(pos, ref, [5, 5] + [0] * 14)


def _panel():
    return dict(state="observed", reference_pairs=6, alternate_pairs=0, other_pairs=0, ambiguous_pairs=0)


@pytest.mark.parametrize("field,expected", [
    ("deleted_bases", "conflicting_evidence"),
    ("insertion_starts", "conflicting_evidence"),
    ("low_or_unknown_mapping_quality", "insufficient_evidence"),
    ("saturated", "insufficient_evidence"),
])
def test_entire_span_required(field, expected):
    points = [_point(100), _point(101), _point(102)]
    points[1][field] = 1
    result = assess_observations(("1", 100, "CCC", "C"), _panel(), points, ploidy=2)
    assert result["state"] == expected


def test_alt_and_direction_overrule_depth():
    target = ("X", 3000001, "C", "T")
    p = _point(target[1])
    p["base_counts_forward_reverse"] = {"C": [9, 1]}
    assert assess_observations(target, _panel(), [p], ploidy=1)["reason"] == "insufficient_bidirectional_support"
    p["base_counts_forward_reverse"] = {"C": [5, 4], "T": [0, 1]}
    assert assess_observations(target, _panel(), [p], ploidy=1)["state"] == "alternate_evidence"


@pytest.fixture
def track():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        genome_tracks.initialize(db)
        db.execute("insert into agi_genome_tracks values(?,?)", (3, json.dumps({"state": "observed"})))
        yield db


def test_mitochondrial_read_fraction_does_not_assign_ploidy(track):
    counts = np.zeros((16, 1), np.uint8)
    counts[0], counts[1], counts[8] = 8, 8, 4
    track.execute("insert into agi_genome_blocks values(?,?,?,?,?)",
                  genome_tracks.encode(3, "M", 1, b"C", counts))
    result = track_review(track, ("MT", 1, "C", "T"))
    assert result["state"] == "specialized_analysis_required"
    assert result["observed_alternate_fraction"] == 0.2


def test_large_span_keeps_gaps_and_structural_evidence(track):
    counts = np.zeros((16, 40), np.uint8)
    counts[0] = 12
    start = genome_tracks.BLOCK + 1
    track.execute("insert into agi_genome_blocks values(?,?,?,?,?)",
                  genome_tracks.encode(3, "X", start, b"A"*40, counts))
    track.execute("create table agi_events(member,chrom,pos,end,event_type,observation,masks_reference)")
    event = dict(id="del", ref="N", alt="<DEL>", info="CIPOS=-1,1;SVLEN=-44",
                 filter="PASS", format="GT:CN", sample="0/1:1")
    track.execute("insert into agi_events values(?,?,?,?,?,?,?)",
                  (9, "X", start-5, start+39, "DEL", json.dumps(event), 1))
    result = track_review(track, ("X", start - 5, "A"*45, "A"))
    assert result["span"]["missing_positions"] == 5
    assert result["span"]["minimum_depth"] == 0
    assert result["span"]["positions_at_min_depth"] == 40
    event, = result["structural_observations"]
    assert event["metrics"]["CN"] == "1"
    assert event["event_info"]["CIPOS"] == "-1,1"
    assert result["state"] == "specialized_analysis_required"


def test_verify_shared_projection_with_panel_owned_fragments(track):
    members = {2: {"read_comparison": {"relationship": "same_reads", "member": 4}},
               4: {"shared_depth_member": 3}}
    assert _projection({"member": 2}, members, {3}) == 3
    members[2]["read_comparison"]["relationship"] = "verified_subset"
    assert _projection({"member": 2}, members, {3}) is None
    ref = b"A"*21 + b"GG" + b"C"*21
    track.execute("insert into agi_genome_blocks values(?,?,?,?,?)",
                  genome_tracks.encode(3, "1", 1, ref, np.zeros((16,len(ref)), np.uint8)))
    read_capture.initialize(track)
    for i, tract in enumerate((b"GG", b"GG", b"G", b"GGG")):
        bases = b"A"*21 + tract + b"C"*21
        blob = zlib.compress(b"\n".join([bases, b"I"*len(bases), b"GG", b"II"]))
        track.execute("insert into agi_read_pairs values(?,?,?,?,?)", (2,"1",22,i,blob))
    result = ProjectedWindow(track, 3).spanning(2, "1", 22, "GG", "G")
    assert result == dict(reference=2, distinct_sequences=1, alternate=1, other=1,
                          ambiguous_placement=0, length_informative=2,
                          forward_only=2, reverse_only=0, right_base="C")
