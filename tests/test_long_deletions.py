"""AGI joint review with public GIAB alleles and synthetic SV, CNV and depth controls."""

from contextlib import closing
import json
import sqlite3

import numpy as np
import pytest

from genomi.active_genome_index import genome_tracks
from genomi.active_genome_index.depth_storage import store_depth
from genomi.active_genome_index.retained_review import deletion_assessments, track_review
from genomi.active_genome_index.source_intake import parse_source
from tests.test_multi_intake import group, opened, vcf


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "long-deletions")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.chdir(tmp_path)


# First three biallelic PASS deletions with len(REF)>30 and len(ALT)==1 from
# HG002 GRCh38 GIAB v4.2.1. Source and digest in evals/retained_truth/inputs.json.
# Retain GT, DP and GQ. Verify observation routing, not de novo SV discovery.
def test_giab_carried_deletions_on_standalone_vcf():
    cases = [
        (839457, "TCCTGGACACACACACCTAGACACACACACCTGGACAAACACA", "1/1:65:52", "zero_copy"),
        (1937841, "ACACCAGGTCCACCTCTGGACACAGGTCCACC", "0/1:885:524", "loss"),
        (3403037, "ACCCTCCTCTGAGTCTTCCTCCCCTTCCCGTG", "1/1:374:366", "zero_copy"),
    ]
    records = [f"chr1 {pos} . {ref} {ref[0]} 50 PASS . GT:DP:GQ {sample}" for pos, ref, sample, _ in cases]
    reader = opened(parse_source(vcf("HG002.vcf", *records, sample="HG002")["path"]))
    targets = [("1", pos, ref, ref[0]) for pos, ref, _, _ in cases]
    results = reader.long_deletion_assessments(targets)
    for allele, (_, _, _, expected) in zip(targets, cases, strict=True):
        review = results[allele]
        assert review["state"] == "specialized_analysis_required"
        assert review["long_deletion"]["state"] == "deletion_signal"
        assert review["structural_observations"][0]["deletion_evidence"] == expected
        assert review == reader.retained_allele_assessment(*allele)


TARGET = ("chr1", 50, "A"*41, "A")


@pytest.mark.parametrize("row,expected", [
    ("1 50 sv N <DEL> 90 PASS END=90;SVTYPE=DEL GT 0/1", "deletion_signal"),
    ("1 50 sv N <DEL> 90 PASS END=90;SVTYPE=DEL GT:FT 0/1:LowQual", "masked"),
    ("1 50 sv N <DEL> 90 PASS END=90;SVTYPE=DEL;CIPOS=-2,1 GT 0/1", "masked"),
    ("1 50 sv N <DEL> 90 PASS END=90;SVTYPE=DEL;IMPRECISE GT 0/1", "masked"),
    ("1 50 sv N <DEL> 90 PASS END=89;SVTYPE=DEL GT 0/1", "masked"),
    ("1 50 sv N <DEL> 90 PASS END=90;SVTYPE=DEL GT ./.", "masked"),
    ("1 50 sv N <DEL> 90 PASS END=90;SVTYPE=DEL GT:CN 0/1:2", "conflicting_evidence"),
    ("1 20 cn N <CNV> 90 PASS END=95;SVTYPE=CNV GT:CN 0/1:1", "deletion_signal"),
    ("1 99 sv N <DEL> 90 PASS END=101;SVTYPE=DEL GT 0/1", "insufficient_evidence"),
])
def test_grouped_events_and_confidence_bounds(row, expected):
    calls = vcf("small.vcf", "1 10 . C G 60 PASS . GT:DP:GQ 0/1:24:40")
    reader = opened(parse_source(group(calls, vcf("events.vcf", row))))
    review = reader.long_deletion_assessments([TARGET])[TARGET]
    assert review["long_deletion"]["state"] == expected
    assert review["long_deletion"]["start"] == 51
    assert review["long_deletion"]["end"] == 90


def test_heterozygous_loss_can_have_full_depth_and_zero_copy_can_conflict():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        genome_tracks.initialize(db)
        db.execute("insert into agi_genome_tracks values(?,?)", (3, json.dumps({"state": "observed"})))
        counts = np.zeros((16, 100), np.uint8)
        counts[0] = 12
        db.execute("insert into agi_genome_blocks values(?,?,?,?,?)",
                   genome_tracks.encode(3, "1", 1, b"A"*100, counts))
        db.execute("create table agi_events(member,chrom,pos,end,event_type,observation,masks_reference)")
        assert track_review(db, TARGET)["long_deletion"]["state"] == "depth_present"
        for gt, expected in [("0/1", "deletion_signal"), ("1/1", "conflicting_evidence")]:
            db.execute("delete from agi_events")
            event = dict(id="del", ref="A", alt="<DEL>", info="SVLEN=-40", filter="PASS", format="GT", sample=gt)
            db.execute("insert into agi_events values(?,?,?,?,?,?,?)", (2, "1", 50, 90, "DEL", json.dumps(event), 1))
            assert track_review(db, TARGET)["long_deletion"]["state"] == expected


@pytest.mark.parametrize("last,expected", [(89, "insufficient_evidence"), (90, "depth_present")])
def test_standalone_alignment_counts_the_deleted_interval(last, expected):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        store_depth(db, 0, [("1", 51, last, 10)])
        observed = deletion_assessments(db, [TARGET])[TARGET]["long_deletion"]
        assert observed["state"] == expected
        assert observed["fragment_depth"] == [{"member": 0, "covered_bases": last - 50}]


def test_standalone_symbolic_vcf_and_copy_number_source():
    for variant in ["<DEL> 90 PASS END=90 GT 0/1", "<CNV> 90 PASS END=90 GT:CN 0/1:1"]:
        source = vcf("calls.vcf", "1 50 event A " + variant)
        reader = opened(parse_source(source["path"]))
        review = reader.retained_allele_assessment(*TARGET)
        assert review["long_deletion"]["state"] == "deletion_signal"


def test_unrelated_variant_only_callset_leaves_deletion_unresolved():
    source = vcf("small.vcf", "1 10 . C G 60 PASS . GT:DP:GQ 0/1:24:40")
    reader = opened(parse_source(source["path"]))
    expected = reader.long_deletion_assessments([TARGET])
    assert expected[TARGET]["long_deletion"]["state"] == "insufficient_evidence"
    assert expected[TARGET]["structural_observations"] == []


def test_screen_keeps_structural_review_separate_from_genotype_counts():
    from genomi.capabilities.rare_variants.gap_review import assess_gaps

    sv = vcf("sv.vcf", "1 50 sv N <DEL> 90 PASS END=90;SVTYPE=DEL GT 0/1")
    reader = opened(parse_source(sv["path"]))
    coverage = {"assessed_variant_count": 0, "not_assessed_variant_count": 1,
                "consulted_sources": ["active_genome_index"]}
    result = {"genes": [dict(gene="TEST", **coverage)]}
    assert not assess_gaps(reader, [], result, coverage, {"TEST": {TARGET}},
                           {TARGET: "overlapping_variant"}, {}, same_build=True)
    row, = result["structural_review"]["rows"]
    assert (row["pos"], row["start"], row["end"], row["state"]) == (50, 51, 90, "deletion_signal")
    assert coverage["long_deletion_states"] == {"deletion_signal": 1}
    assert coverage["assessed_variant_count"] == 0
    assert result["sensitivity"]["state"] == "no_comparable_read_evidence"
