"""Check copy identity separately from allele order and total dosage in VCF 4.5."""

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)

TEXT_PS = '##FORMAT=<ID=PS,Number=1,Type=String,Description="Phase set">\n'


@pytest.fixture(params=[False, True], ids=["forward", "reversed"])
def read_calls(request, tmp_path):
    def build(rows, *, header=""):
        path = tmp_path / "calls.vcf"
        path.write_text(
            f"##fileformat=VCFv4.5\n##reference=GRCh38\n{header}"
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


@pytest.mark.parametrize("header,conflicts", [
    (TEXT_PS, {100, 115}),
    ("", {110, 115}),
    (TEXT_PS.replace("String", "Integer"), {110, 115}),
    (TEXT_PS.replace("Number=1", "Number=."), set()),
    (TEXT_PS * 2, set()),
], ids=["scalar-string", "undeclared", "integer", "variable-length", "duplicate"])
def test_only_declared_scalar_text_ps_preserves_literal_identifiers(read_calls, header, conflicts):
    reader = read_calls([
        (pos, "A", "C", gt, ":PS", ":" + label)
        for pos, first, second, left in [
            (100, "block_A", "block_A", "0|1"),
            (110, "007", "7", "0|1"),
            (115, "7", "7", "0|1"),
            (120, "block_A", "block_A", "0/1"),
            (130, "block_A", "block_a", "0|1"),
            (140, ".", ".", "0|1"),
        ]
        for gt, label in [(left, first), ("1|0", second)]
    ], header=header)
    for pos in (100, 110, 115, 120, 130, 140):
        check(reader, pos, pos in conflicts)
        (dose,) = reader.dosage_for_variants([
            dict(chrom="1", pos=pos, variant_index=0, effect_weight=1, effect_allele="C", other_allele="A")
        ])
        if pos in conflicts:
            assert (dose["status"], dose["reason"]) == ("excluded", "conflicting_genotype_calls")
        else:
            assert dose["effect_allele_dosage"] == 1


@pytest.mark.parametrize("second,conflict", [("block_A", True), ("block_B", False)])
def test_text_ps_survives_overlapping_substitutions_and_dosage(read_calls, second, conflict):
    reader = read_calls([
        (98, "TGA", "TGC", "0|1", ":PS", ":block_A"),
        (99, "GA", "GC", "1|0", ":PS", ":" + second),
    ], header=TEXT_PS)
    sites = reader.classify_site_calls([("1", 98), ("1", 99)])
    assert [s["state"] for s in sites] == ["conflicting_calls" if conflict else "called"] * 2
    with reader.locus_genotypes() as resolver:
        for pos, ref, alt in [(98, "TGA", "TGC"), (99, "GA", "GC"), (100, "A", "C")]:
            support = resolver.resolve_locus_genotype("1", pos, ref, alt)
            if conflict:
                assert support["site_observation"]["site_status"] == "conflicting_genotypes"
                assert support["sample_observation"]["alt_allele_count"] is None
            else:
                assert support["support_status"] == "supported"
                assert support["sample_observation"]["alt_allele_count"] == 1
    (dose,) = reader.dosage_for_variants([
        dict(chrom="1", pos=98, variant_index=0, effect_weight=1, effect_allele="TGC", other_allele="TGA")
    ])
    if conflict:
        assert (dose["status"], dose["reason"]) == ("excluded", "conflicting_genotype_calls")
    else:
        assert (dose["status"], dose["effect_allele_dosage"]) == ("matched", 1)


def test_text_ps_copy_identity_is_local_to_a_sample_and_contig(tmp_path):
    path = tmp_path / "cohort.vcf"
    path.write_text(
        f"##fileformat=VCFv4.2\n##reference=GRCh38\n{TEXT_PS}"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tFIRST\tSECOND\n"
        + "".join(
            f"{chrom}\t{pos}\t.\t{ref}\t{alt}\t.\tPASS\t.\tGT:DP:GQ:PS\t"
            f"{first}:30:80:block_A\t{second}:30:80:block_A\n"
            for chrom, first, second in [("1", "0|1", "1|0"), ("2", "1|0", "0|1")]
            for pos, ref, alt in [(98, "TGA", "TGC"), (100, "A", "C"), (100, "A", "C")]
        )
    )
    index = tmp_path / "calls.sqlite"
    create_active_genome_index(path, index, parallel_workers=1)
    path.unlink()
    reader = open_reader(index, need=ActiveGenomeIndexNeed.REFERENCE)
    sites = [(chrom, pos) for chrom in "12" for pos in (98, 100)]
    assert [row["state"] for row in reader.classify_site_calls(sites)] == ["called"] * 4
    with reader.locus_genotypes() as resolver:
        for chrom, expected in [("1", ["A|C", "C|A"]), ("2", ["C|A", "A|C"])]:
            for sample, gt in enumerate(expected):
                call = resolver.resolve_locus_genotype(chrom, 100, "A", "C", sample_index=sample)
                assert call["support_status"] == "supported"
                assert call["sample_observation"]["observed_genotype"] == gt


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
