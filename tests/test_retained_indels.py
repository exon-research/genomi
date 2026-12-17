"""Technical short-indel support, including GIAB-derived reference observations."""

import json
from pathlib import Path

import pytest

from genomi.active_genome_index.paired_windows import reverse
from genomi.active_genome_index.retained_assessment import assess_observations
from genomi.active_genome_index.retained_indels import review_spanning, spanning_counts
from genomi.runtime.research_parameters import parameter_groups, research_parameters

EXAMPLES = json.loads((Path(__file__).resolve().parents[1] / "evals/retained_truth/indels.json").read_text())
LEFT, RIGHT = b"AGTTAGTTCTCACTTCCAGTA", b"CATGCAGTGTCTTACAGTGGA"


@pytest.mark.parametrize("sample,a,panel,points,ploidy,truth,state,spans", EXAMPLES)
def test_public_reference_genotype(sample, a, panel, points, ploidy, truth, state, spans):
    initial = assess_observations(a, panel, points, ploidy=ploidy)
    assert initial["state"] == state
    result = review_spanning(a, initial, spans, panel["reference_pairs"])
    assert truth == "reference"
    assert result["state"] == "indel_reference_supported"
    assert result["local_genotype"] == ("0" if ploidy == 1 else "0/0")


def _pair(one, two=b"G"):
    return dict(r1=one.decode(), r1_quality="I" * len(one), r2=two.decode(), r2_quality="I" * len(two))


def _review(pairs, ref="A", alt="AT", ploidy=2):
    spans = spanning_counts(pairs, LEFT, RIGHT, ref, alt)
    return review_spanning(("1", 100, ref, alt), dict(state="local_sequence_supported", ploidy=ploidy),
                           spans, len(pairs))


def _reads(ref=b"A"):
    anchor = LEFT + ref + RIGHT
    return [_pair(b"G" * (i+1) + (anchor if i < 3 else reverse(anchor)) + b"A") for i in range(6)]


def test_direction_and_pair_limits_follow_call_context():
    reads = _reads()
    assert _review(reads)["state"] == "indel_reference_supported"
    properties = parameter_groups()["retained_reads"]["properties"]
    with research_parameters(properties, {"min_reads_per_direction": 4}):
        assert _review(reads)["indel_limitation"] == "insufficient_directional_fragments"
    with research_parameters(properties, {"min_reference_pairs": 7}):
        assert _review(reads)["reason"] == "incomplete_spanning_evidence"
    assert _review(reads, ploidy=None)["reason"] == "unresolved_ploidy"


def test_one_fragment_cannot_vote_for_both_strands_or_hide_another_tract():
    anchor = LEFT + b"A" + RIGHT
    pairs = [_pair(anchor + b"T", reverse(anchor) + b"T" * i) for i in range(1, 8)]
    result = _review(pairs)
    assert result["spanning_pairs"]["reference"] == 7
    assert result["indel_limitation"] == "insufficient_directional_fragments"
    for other in (b"AT", b"AGGG", b""):
        pairs[0] = _pair(anchor, LEFT + other + RIGHT)
        assert _review(pairs)["state"] == "conflicting_evidence"


def test_insertion_and_duplicate_dropout_and_incomplete_replay():
    assert _review(_reads(), alt="ATTTT")["indel_limitation"] == "insufficient_length_informative_pairs"
    pairs = _reads()
    pairs.append(pairs[0])
    assert _review(pairs)["indel_limitation"] == "duplicate_fragments"
    pairs[0]["r1_quality"] = "!" * len(pairs[0]["r1"])
    assert _review(pairs)["reason"] == "incomplete_spanning_evidence"


@pytest.mark.parametrize("ref,alt,reason", [
    ("AT", "A", "concordant_anchored_indel"),
    ("AA", "A", "shiftable_indel"),
    ("AC", "A", "shiftable_indel"),
    ("A", "AC", "shiftable_indel"),
    ("A", "ATA", "shiftable_indel"),
    ("AG", "CT", "not_simple_anchored_indel"),
    ("AG", "C", "not_simple_anchored_indel"),
])
def test_only_unique_simple_anchored_changes(ref, alt, reason):
    result = _review(_reads(ref.encode()), ref, alt)
    assert result.get("indel_limitation", result["reason"]) == reason


def test_cross_window_ambiguity_cannot_hide_another_placement():
    pair = _pair(LEFT + b"A" + RIGHT + b"T" + RIGHT)
    assert _review(_reads() + [pair])["reason"] == "discordant_spanning_sequence"


def test_replay_preserves_public_alternate_evidence():
    cases = json.loads((Path(__file__).resolve().parents[1] / "evals/retained_truth/examples.json").read_text())
    alternates = [case for case in cases if case[5] == "alternate" and len(case[1][2]) != len(case[1][3])]
    assert alternates
    for _, allele, panel, points, ploidy, _, state in alternates:
        result = assess_observations(allele, panel, points, ploidy=ploidy)
        assert review_spanning(allele, result, None, panel["reference_pairs"])["state"] == state
