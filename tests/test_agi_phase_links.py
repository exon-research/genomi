"""Check copy identity separately from allele order and total dosage in VCF 4.5."""

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)


@pytest.fixture(params=[False, True], ids=["forward", "reversed"])
def read_calls(request, tmp_path):
    def build(rows):
        path = tmp_path / "calls.vcf"
        path.write_text(
            "##fileformat=VCFv4.5\n##reference=GRCh38\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            + "".join(
                f"1\t{pos}\t.\t{ref}\t{alt}\t.\tPASS\t.\tGT:DP:GQ{fmt}\t{gt}:30:80{value}\n"
                for pos, ref, alt, gt, fmt, value in (
                    reversed(rows) if request.param else rows
                )
            )
        )
        index = tmp_path / "calls.sqlite"
        create_active_genome_index(path, index, parallel_workers=1)
        return open_reader(index, need=ActiveGenomeIndexNeed.REFERENCE)

    return build


def check(reader, pos, conflict):
    entry = reader.classify_site_calls([("1", pos)])[0]
    observation = reader.resolve_locus_genotype("1", pos, "A", "C")
    if conflict:
        assert entry["state"] == "conflicting_calls"
        assert observation["support_status"] == "unknown"
        assert observation["site_observation"]["site_status"] == "conflicting_genotypes"
        assert observation["sample_observation"]["alt_allele_count"] is None
    else:
        assert entry["state"] == "called"
        assert observation["support_status"] == "supported"
        assert observation["site_observation"]["alt_allele_count"] == 1


def test_phase_requires_the_same_copy(read_calls):
    # PS associates positions within a set. PSL associates the named copy,
    # even if the next record places it in a different column of GT.
    cases = [
        (("0|1", "", ""), ("1|0", "", ""), True),
        (("0|1", ":PS", ":7"), ("1|0", ":PS", ":07"), True),
        (("0|1", ":PS", ":7"), ("1|0", ":PS", ":8"), False),
        (("0|1", ":PS", ":."), ("1|0", ":PS", ":."), False),
        (("0|1", ":PS", ""), ("1|0", ":PS", ""), False),
        (("0|1", ":PS", ""), ("1|0", "", ""), False),
        (("0|1", ":PSL", ":a,b"), ("1|0", ":PSL", ":b,a"), False),
        (("0|1", ":PSL", ":a,b"), ("0|1", ":PSL", ":b,a"), True),
        (("0|1", ":PSL", ":a,b"), ("1|0", ":PSL", ":c,d"), False),
        (("0|1", ":PSL", ":a,b"), ("1|0", ":PSL", ":a,b"), True),
        (("0|1", ":PSL", ":a,b"), ("1|0", "", ""), False),
        (("0|1", ":PSL", ":7,b"), ("1|0", ":PS", ":7"), False),
        (("0|1", ":PS:PSL", ":7:."), ("1|0", ":PS", ":7"), True),
        (("0|1", ":PS:PSL", ":.:a,b"), ("0|1", ":PSL", ":b,a"), True),
        (("|0/1", ":PSL", ":a,."), ("1|0", ":PSL", ":a,b"), True),
        (("|0/1", ":PSL", ":a,."), ("1|0", ":PSL", ":b,a"), False),
        (("0|1", ":PSL", ":.,b"), ("1|0", ":PSL", ":c,b"), True),
    ]
    reader = read_calls(
        [
            (i * 10, "A", "C", *record)
            for i, (left, right, _) in enumerate(cases, 1)
            for record in (left, right)
        ]
    )
    for i, (_, _, conflict) in enumerate(cases, 1):
        check(reader, i * 10, conflict)
        if conflict:
            result = reader.resolve_locus_genotype("1", i * 10, "A", "C")
            assert "same copy" in result["sample_observation"]["limitation"]


@pytest.mark.parametrize("other,conflict", [("b,a", False), ("a,b", True)])
def test_split_alternates_can_only_share_a_position_on_different_copies(
    read_calls, other, conflict
):
    reader = read_calls(
        [
            (100, "A", "C", "0|1", ":PSL", ":a,b"),
            (100, "A", "G", "0|1", ":PSL", ":" + other),
        ]
    )
    check(reader, 100, conflict)


@pytest.mark.parametrize("other,conflict", [("b,a", False), ("a,b", True)])
def test_named_copies_persist_through_projection_and_padding(
    read_calls, other, conflict
):
    reader = read_calls(
        [
            (98, "TGA", "TGC", "0|1", ":PSL", ":a,b"),
            (100, "A", "C", "1|0", ":PSL", ":" + other),
            (200, "A", "C", "0|1", ":PSL", ":a,b"),
            (200, "AT", "CT", "1|0", ":PSL", ":" + other),
        ]
    )
    check(reader, 100, conflict)
    check(reader, 200, conflict)


@pytest.mark.parametrize(
    "left,right,conflict",
    [
        (("|0/1", "a,."), ("|0/1", "a,."), True),
        (("|0/1", "a,."), ("1|0", "b,a"), True),
        (("|0/1", "a,."), ("0|1", "b,a"), False),
        (("|0/1/1", "a,.,."), ("|0/1/0", "a,.,."), True),
        (("|0|0/1", "a,b,."), ("|0|0/1", "b,a,."), True),
        (("|0|0/1", "a,b,."), ("|0|1/0", "b,a,."), False),
    ],
)
def test_all_split_alts_need_room_in_the_same_genotype(
    read_calls, left, right, conflict
):
    # The zero on a split row excludes that ALT from a named copy. Two
    # distinct names on one record cannot occupy the same remaining slot.
    rows = [
        (100, "A", alt, gt, ":PSL", ":" + links)
        for alt, (gt, links) in zip("CG", (left, right), strict=True)
    ]
    reader = read_calls(rows)
    check(reader, 100, conflict)


@pytest.mark.parametrize(
    "first,second,fmt,labels",
    [
        ("0|1", "0|1", ":PS", (":7", ":7")),
        ("0|1", "1|0", ":PSL", (":a,b", ":b,a")),
        ("0/1", "1/0", "", ("", "")),
        ("0|1", "1|0", ":PS", (":7", ":7")),
    ],
)
def test_projected_dosage_cannot_come_from_one_of_two_split_rows(
    read_calls, first, second, fmt, labels
):
    # No record begins at the queried position. The upstream ALT alleles
    # either conflict or both encode C. Neither can justify just one C.
    reader = read_calls(
        [
            (98, "TGA", "TGC", first, fmt, labels[0]),
            (98, "TGA", "TAC", second, fmt, labels[1]),
        ]
    )
    result = reader.resolve_locus_genotype("1", 100, "A", "C")
    assert result["support_status"] == "unknown"
    assert result["sample_observation"]["alt_allele_count"] is None
    assert result["accepted_report_evidence_classes"] == []


def test_compatible_projection_of_a_single_source_anchor(read_calls):
    reader = read_calls(
        [
            (98, "TGA", "TGC", "0|1", ":PSL", ":a,b"),
            (98, "TGA", "TGC", "1|0", ":PSL", ":b,a"),
        ]
    )
    result = reader.resolve_locus_genotype("1", 100, "A", "C")
    assert result["support_status"] == "supported"
    assert result["sample_observation"]["alt_allele_count"] == 1


@pytest.mark.parametrize("last,conflict", [("|1/0", False), ("|0/1", True)])
def test_a_shared_copy_cannot_switch_alleles_between_partial_lists(
    read_calls, last, conflict
):
    # Copy t carries C. The co-observed pairs t,s and s,u must each fit
    # the same diploid genotype. Therefore u must also carry C.
    reader = read_calls(
        [
            (100, "A", "C", "|1/0", ":PSL", ":t,."),
            (100, "A", "G", "0|0", ":PSL", ":t,s"),
            (100, "A", "T", "0|0", ":PSL", ":s,u"),
            (100, "A", "C", last, ":PSL", ":u,."),
        ]
    )
    check(reader, 100, conflict)
