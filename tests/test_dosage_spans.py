"""Panel dosage must account for the complete reference span of each term."""

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)
from tests.test_agi_evidence_bounds import write_vcf


def reader_for(tmp_path, *rows):
    source = write_vcf(
        tmp_path / "sample.vcf", *rows, header="##contig=<ID=chr1,length=10>"
    )
    index = tmp_path / "index.sqlite"
    create_active_genome_index(source, index)
    return open_reader(index, need=ActiveGenomeIndexNeed.REFERENCE)


def term(pos, effect, other, ref=None):
    return dict(
        chrom="1", pos=pos, effect_allele=effect, other_allele=other,
        reference_allele=ref, variant_index=pos, effect_weight=2,
    )


@pytest.mark.parametrize("ref", [None, "AA"])
def test_later_anchor_must_fit_even_when_the_score_omits_ref(tmp_path, ref):
    reader = reader_for(
        tmp_path,
        "1 9 . AA GG . PASS . GT:DP:GQ 1:23:60",
        "chr1 10 . AC GC . PASS . GT:DP:GQ 1:23:60",
    )
    for effect, other in [("GG", "AA"), ("AA", "GG")]:
        (result,) = reader.dosage_for_variants([term(9, effect, other, ref)])
        assert (result["status"], result["reason"]) == ("excluded", "outside_declared_contig")


@pytest.mark.parametrize("gt,status,reason", [
    ("1", "matched", None),
    ("0", "excluded", "conflicting_genotype_calls"),
    (".", "missing", "no_call"),
])
def test_multi_base_call_must_agree_with_secondary_anchor(tmp_path, gt, status, reason):
    reader = reader_for(
        tmp_path,
        "1 9 . AA GG . PASS . GT:DP:GQ 1:23:60",
        f"1 10 . A G . PASS . GT:DP:GQ {gt}:23:60",
    )
    forward, reverse = reader.dosage_for_variants([term(9, "GG", "AA"), term(9, "AA", "GG")])
    for result in (forward, reverse):
        assert (result["status"], result.get("reason")) == (status, reason)
    if status == "matched":
        assert [forward["effect_allele_dosage"], reverse["effect_allele_dosage"]] == [1, 0]


@pytest.mark.parametrize("phase_set,expected", [("5", "excluded"), ("6", "matched")])
def test_overlapping_calls_preserve_their_own_phase_sets(tmp_path, phase_set, expected):
    reader = reader_for(
        tmp_path,
        "1 9 . AA GG . PASS . GT:PS 0|1:5",
        f"1 10 . A G . PASS . GT:PS 1|0:{phase_set}",
    )
    (result,) = reader.dosage_for_variants([term(9, "AA", "GG")])
    assert result["status"] == expected


def test_truncated_span_cannot_supply_a_dosage(tmp_path):
    reader = reader_for(
        tmp_path,
        "1 9 . AA GG . PASS . GT 1",
        *(["1 10 . A G . PASS . GT 1"] * 500),
    )
    (result,) = reader.dosage_for_variants([term(9, "AA", "GG")])
    assert (result["status"], result["reason"]) == ("missing", "locus_records_truncated")


def test_interior_reference_inference_requires_complete_span(tmp_path):
    reader = reader_for(tmp_path, "1 2 . A <NON_REF> . PASS END=5 GT:DP:GQ 0/0:23:60")
    full, partial, reverse, point = reader.dosage_for_variants([
        term(3, "G", "AAA", "AAA"),
        term(5, "G", "AAA", "AAA"),
        term(3, "AAA", "G", "AAA"),
        term(5, "A", "G", "A"),
    ])
    assert [full["contribution"], reverse["contribution"], point["contribution"]] == [0, 4, 4]
    assert (partial["status"], partial["reason"]) == ("missing", "incomplete_reference_interval")
    assert (partial["record"]["pos"], partial["record"]["end"]) == (2, 5)


@pytest.mark.parametrize("row,reason", [
    ("C G . PASS . GT:DP:GQ 0/0:23:60", "reference_mismatch"),
    ("A G . PASS . GT:DP:GQ 0/0:0:60", "zero_depth_reference_block"),
    ("A G . PASS . GT:DP:GQ 0:23:60", "conflicting_genotype_calls"),
    ("A G . PASS . GT:DP:GQ 0/1:23:60", "overlapping_variant"),
    ("A G . PASS . GT:DP:GQ 0/0:23:60", None),
])
def test_interior_reference_inference_accounts_for_other_observations(tmp_path, row, reason):
    reader = reader_for(
        tmp_path,
        "1 2 . A <NON_REF> . PASS END=5 GT:DP:GQ 0/0:23:60",
        f"1 4 . {row}",
    )
    (result,) = reader.dosage_for_variants([term(3, "AAA", "G", "AAA")])
    if reason:
        assert result["reason"] == reason
    else:
        assert result["effect_allele_dosage"] == 2


def test_outsize_anchors_do_not_block_valid_insertions_in_either_orientation(tmp_path):
    reader = reader_for(tmp_path, "1 10 . A AGGG . PASS . GT:DP:GQ 1/1:23:60")
    huge = dict(term(2**63, "G", "A"), chrom="Un_x")
    low, alt, high, ref, repeated = reader.dosage_for_variants([
        dict(huge, pos=-(2**63) - 1), term(10, "AGGG", "A"), huge,
        term(10, "A", "AGGG"), huge,
    ])
    assert high == repeated
    for result in [low, high]:
        assert (result["status"], result["reason"]) == ("excluded", "invalid_coordinate")
    assert [alt["effect_allele_dosage"], ref["effect_allele_dosage"]] == [2, 0]


def test_interior_reference_keeps_evidence_of_the_block_literal_bases(tmp_path):
    reader = reader_for(tmp_path, "1 2 . ACCC <NON_REF> . PASS END=6 GT:DP:GQ 0/0:23:60")
    full, mismatch, inside, point, overlap, invalid = reader.dosage_for_variants([
        term(3, "CCC", "G", "CCC"), term(3, "AAA", "G", "AAA"),
        term(4, "G", "C", "C"), term(4, "A", "G", "A"),
        term(5, "CT", "G", "CT"), term(5, "TT", "G", "TT"),
    ])
    assert full["effect_allele_dosage"] == overlap["effect_allele_dosage"] == 2
    assert inside["effect_allele_dosage"] == 0
    for bad in (mismatch, point, invalid):
        assert bad["status"] == "missing"
        assert bad["reason"] == "reference_mismatch"


@pytest.mark.parametrize("depth", [23, 24])
def test_adjacent_reference_segments_support_full_span_only(tmp_path, depth):
    reader = reader_for(
        tmp_path,
        "1 2 . A <NON_REF> . PASS END=3 GT:DP:GQ 0/0:23:60",
        f"1 4 . A <NON_REF> . PASS END=6 GT:DP:GQ 0/0:{depth}:60",
    )
    full, point, long = reader.dosage_for_variants([
        term(3, "AAA", "G", "AAA"), term(3, "A", "G", "A"), term(3, "AAAAA", "G", "AAAAA"),
    ])
    assert full["effect_allele_dosage"] == point["effect_allele_dosage"] == 2
    assert long["reason"] == "incomplete_reference_interval"
    if depth == 24:
        (other,) = full["record"]["additional_reference_records"]
        assert (other["pos"], other["end"], other["depth"]) == (4, 6, 24)
        assert point["record"].get("additional_reference_records", []) == []


def test_separate_reference_segments_do_not_fill_internal_gap(tmp_path):
    reader = reader_for(
        tmp_path,
        "1 2 . A <NON_REF> . PASS END=3 GT:DP:GQ 0/0:23:60",
        "1 5 . A <NON_REF> . PASS END=6 GT:DP:GQ 0/0:24:60",
    )
    (gap,) = reader.dosage_for_variants([term(3, "AAA", "G", "AAA")])
    assert gap["reason"] == "incomplete_reference_interval"


@pytest.mark.parametrize("start", [1, 2])
def test_redundant_short_reference_block_does_not_shorten_a_complete_one(tmp_path, start):
    reader = reader_for(
        tmp_path,
        f"1 {start} . A <NON_REF> . PASS END=6 GT:DP:GQ 0/0:24:60",
        "1 2 . A <NON_REF> . PASS END=3 GT:DP:GQ 0/0:23:60",
    )
    result, = reader.dosage_for_variants([term(3, "AAA", "G", "AAA")])
    assert result["effect_allele_dosage"] == 2


@pytest.mark.parametrize("depth", [23, 24])
def test_score_at_a_block_start_checks_covered_bases(tmp_path, depth):
    reader = reader_for(
        tmp_path,
        "1 2 . A <NON_REF> . PASS END=2 GT:DP:GQ 0/0:23:60",
        f"1 3 . A <NON_REF> . PASS END=6 GT:DP:GQ 0/0:{depth}:60",
    )
    result, = reader.dosage_for_variants([term(3, "AAA", "G", "AAA")])
    assert result["effect_allele_dosage"] == 2
    assert result["record"]["reference_base_source"] == "supplied_allele"


@pytest.mark.parametrize("second", [
    "PASS . GT:DP:GQ 0/0:0:60", "PASS . GT:DP:GQ 0/0:23:0",
    "FAIL . GT:DP:GQ 0/0:23:60", "PASS . GT:DP:GQ:FT 0/0:23:60:fail",
])
def test_direct_multibase_reference_cannot_skip_unusable_secondary_rows(tmp_path, second):
    reader = reader_for(
        tmp_path, "1 9 . AA GG . PASS . GT:DP:GQ 0/0:23:60", f"1 10 . A G . {second}",
    )
    result, = reader.dosage_for_variants([term(9, "AA", "GG", "AA")])
    assert result["status"] in {"missing", "excluded"}


def test_unlisted_score_allele_does_not_become_a_direct_zero(tmp_path):
    reader = reader_for(tmp_path, "1 9 . AA GG . PASS . GT:DP:GQ 1:23:60")
    a, b = reader.dosage_for_variants([term(9, "CC", "GG"), term(9, "GG", "CC")])
    assert a["status"] == b["status"] == "missing"
    assert (a["reason"], b["reason"]) == ("effect_allele_not_in_record", "other_allele_not_in_record")


@pytest.mark.parametrize("ref", [None, "AA"])
@pytest.mark.parametrize("alt", ["GG", "A"])
def test_padded_reference_genotype_at_exact_site_keeps_its_count(tmp_path, ref, alt):
    reader = reader_for(tmp_path, f"1 9 . AA {alt} . PASS . GT:DP:GQ 0/0:23:60")
    first, second, interior = reader.dosage_for_variants([
        term(9, "AA", alt, ref), term(9, alt, "AA", ref), term(10, "A", "G", "A"),
    ])
    assert first["effect_allele_dosage"] == 2
    assert second["effect_allele_dosage"] == 0
    assert first["record"]["end"] == 9
    assert interior["status"] == "missing"


def test_explicit_sample_block_length_still_takes_priority_over_padding(tmp_path):
    reader = reader_for(tmp_path, "1 9 . AA GG,<NON_REF> . PASS . GT:LEN:DP:GQ 0/0:1:23:60")
    result, = reader.dosage_for_variants([term(9, "GG", "AA", "AA")])
    assert result["reason"] == "incomplete_reference_interval"


@pytest.mark.parametrize("alt,gt,reason", [
    ("A,C", "0/1", "invalid_allele_declaration"),
    ("C,C", "1/2", "invalid_allele_declaration"),
    ("C,*", "0/2", "unresolved_called_allele"),
    ("C,<DEL>", "1/2", "unresolved_called_allele"),
    ("C,N", "0/2", "unresolved_called_allele"),
    ("C,<NON_REF>", "0/1", None),
    ("C,*", "0/1", None),
])
def test_effect_only_model_requires_an_unambiguous_call(tmp_path, alt, gt, reason):
    reader = reader_for(tmp_path, f"1 3 . A {alt} . PASS . GT:DP:GQ {gt}:23:60")
    dose, = reader.dosage_for_variants([term(3, "C", "")])
    if reason:
        assert (dose["status"], dose["reason"]) == ("missing", reason)
    else:
        assert dose["effect_allele_dosage"] == 1


@pytest.mark.parametrize("alt", [".", "<NON_REF>", "<*>"])
def test_block_anchor_cannot_choose_the_reference_length_for_an_indel(tmp_path, alt):
    reader = reader_for(tmp_path, f"1 3 . A {alt} . PASS END=6 GT:DP:GQ 0/0:23:60")
    short, long, snv, insertion, deletion = reader.dosage_for_variants([
        term(3, "A", "AC"), term(3, "AC", "A"), term(3, "A", "C"),
        term(3, "A", "AC", "A"), term(3, "A", "AC", "AC"),
    ])
    for dose in (short, long):
        assert (dose["status"], dose["reason"]) == ("missing", "unresolved_reference_base")
    assert [row["effect_allele_dosage"] for row in (snv, insertion, deletion)] == [2, 2, 0]


@pytest.mark.parametrize("metrics", ["0:30:.", "0:30", "-1:30:0", ".:30:0"])
def test_reference_minimum_preserves_known_zero_depth(tmp_path, metrics):
    reader = reader_for(tmp_path, f"1 3 . A <NON_REF> . PASS END=7 GT:DP:GQ:MIN_DP 0/0:{metrics}")
    for dose in reader.dosage_for_variants([term(3, "A", "C"), term(5, "G", "A", "A")]):
        assert (dose["status"], dose["reason"]) == ("missing", "zero_depth_reference_block")
        assert dose["record"]["depth"] == 0
