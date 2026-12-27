"""Diploid projection of disjoint ALT lists at one literal VCF site."""

import copy
from itertools import permutations

import pysam
import pytest

from genomi import Callsets, project_haplotypes

HEADER = """##fileformat=VCFv4.3
##contig=<ID=1,length=10000>
##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
##FORMAT=<ID=PS,Number=1,Type=Integer,Description="Phase set">
##FORMAT=<ID=FT,Number=1,Type=String,Description="Sample filter">
#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS
"""


def decode(rows, end=12):
    return Callsets.decode(
        ("\t".join(line.split()) for line in rows),
        1,
        10,
        end,
        header=HEADER,
        genome_build="GRCh38",
    )


def test_indexed_and_live_split_calls_agree_with_one_multiallelic_record(tmp_path):
    rows = [
        "1 10 . A T . PASS . GT:PS 1|0:7",
        "1 10 . A C . PASS . GT:PS 0|1:7",
        "1 12 . G T . PASS . GT:PS 1|0:7",
    ]
    joint = decode(["1 10 . A T,C . PASS . GT:PS 1|2:7", rows[-1]])
    expected = project_haplotypes(joint, "ACG")
    assert expected.pairs == (("CCG", "TCT"),)
    path = tmp_path / "split.vcf"
    path.write_text(HEADER + "".join("\t".join(line.split()) + "\n" for line in rows))
    indexed = pysam.tabix_index(str(path), preset="vcf")
    with Callsets({"s": indexed}, genome_build="GRCh38") as panel:
        selected = panel.query("1", 10, 12)["s"]
        (joined,) = panel.join_sites([{"chrom": "1", "pos": 10, "end": 12}])
    with pysam.VariantFile(indexed) as vcf:
        read = Callsets.decoder(vcf.header, genome_build="GRCh38")
        live = read(vcf.fetch("1", 9, 12), "1", 10, 12)
    for group in (
        selected,
        joined["samples"]["s"],
        live,
        *map(decode, permutations(rows)),
    ):
        before = copy.deepcopy(group)
        assert project_haplotypes(group, "acg", max_configurations=1) == expected
        assert group == before


@pytest.mark.parametrize("gt", ["0/1:7", "1|0:8", "1|0:.", "1|0"])
def test_unlinked_distal_call_retains_both_orientations(gt):
    group = decode(
        [
            "1 10 . A T . PASS . GT:PS 1|0:7",
            "1 10 . A C . PASS . GT 1/0",
            f"1 12 . G T . PASS . GT:PS {gt}",
        ]
    )
    result = project_haplotypes(group, "ACG", max_configurations=2)
    assert result.pairs == (("CCG", "TCT"), ("CCT", "TCG"))
    assert (
        project_haplotypes(group, "ACG", max_configurations=1).reason
        == "configuration_limit"
    )


def test_opposite_copies_constrain_both_distal_phase_sets_and_cycles():
    rows = [
        "1 10 . A T . PASS . GT:PS 1|0:7",
        "1 11 . C A . PASS . GT:PS 1|0:7",
        "1 11 . C G . PASS . GT:PS 1|0:8",
        "1 12 . G T . PASS . GT:PS 1|0:8",
    ]
    assert project_haplotypes(decode(rows), "ACG").pairs == (("AGT", "TAG"),)
    # The new split requires the opposite relationship between the same sets.
    rows.append("1 12 . G C . PASS . GT:PS 0|1:7")
    result = project_haplotypes(decode(rows), "ACG")
    assert (result.pairs, result.reason) == ((), "inconsistent_phase")


def test_zero_dosage_preserves_filter_indexes_and_copy_links():
    rows = [
        "1 10 . A T . PASS . GT:PSL 1|0:a,.",
        "1 11 . C G . PASS . GT:PSL:FT 0|0:a,b:warn",
        "1 11 . C A . Low . GT 1/1",
        "1 12 . G T . PASS . GT:PSL 1|0:b,.",
    ]
    group = decode(rows)
    result = project_haplotypes(group, "ACG")
    assert result.pairs == (("AAT", "TAG"),)
    assert result.unverified_filters == (1, 2)
    rows[2] = "1 11 . C A . Low . GT:PSL 0|0:b,c"
    rows[3] = "1 12 . G T . PASS . GT:PSL 1|0:c,a"
    assert project_haplotypes(decode(rows), "ACG").reason == "inconsistent_phase"


@pytest.mark.parametrize(
    "first,second,expected",
    [
        ("0/0", "0/0", ("ACG", "ACG")),
        ("0/0", "0/1", ("ACG", "GCG")),
        ("1/1", "0/0", ("TCG", "TCG")),
        ("1/2", "0/0", ("CCG", "TCG")),
        ("0/2", "0/1", ("CCG", "GCG")),
    ],
)
def test_zero_excludes_every_alt_on_its_own_row(first, second, expected):
    rows = [
        f"1 10 . a T,c . PASS . GT {first}",
        f"1 10 . A G . PASS . GT {second}",
    ]
    for order in permutations(rows):
        assert project_haplotypes(decode(order), "ACG").pairs == (expected,)


@pytest.mark.parametrize(
    "other,reason",
    [
        ("1 10 . A T . PASS . GT 0/1", "overlapping_records"),
        ("1 10 . A t . PASS . GT 0/0", "overlapping_records"),
        ("1 10 . A C,T . PASS . GT 0/1", "overlapping_records"),
        ("1 10 . A C,c . PASS . GT 0/1", "overlapping_records"),
        ("1 10 . A C,A . PASS . GT 0/1", "overlapping_records"),
        ("1 10 . A . . PASS . GT 0/0", "overlapping_records"),
        ("1 10 . A C,<NON_REF> . PASS . GT 0/1", "overlapping_records"),
        ("1 10 . A C . PASS . GT 1/1", "overlapping_records"),
        ("1 10 . AC A . PASS . GT 0/1", "overlapping_records"),
        ("1 10 . A C . PASS . GT:PS 1|0:7", "inconsistent_phase"),
        ("1 10 . A C . PASS . GT:PSL 1|0:x,x", "unsupported_phase"),
        ("1 10 . A C . PASS . GT ./1", "incomplete_call"),
        ("1 10 . A * . PASS . GT 1/0", "nonliteral_allele"),
        ("1 10 . C A . PASS . GT 1/0", "reference_mismatch"),
        ("1 10 . ACGT A . PASS . GT 1/0", "crosses_boundary"),
    ],
)
def test_ambiguous_or_incompatible_records_block_the_whole_window(other, reason):
    group = decode(["1 10 . A T . PASS . GT:PS 1|0:7", other])
    result = project_haplotypes(group, "ACG")
    assert (result.pairs, result.reason) == ((), reason)
    if reason != "inconsistent_phase":
        assert result.record_index == 1


def test_split_indels_apply_once_and_count_both_sequences_before_deduplication():
    rows = [
        "1 10 . AC A . PASS . GT 0/1",
        "1 10 . AC ACT . PASS . GT 0/1",
        "1 12 . G T . PASS . GT 0/1",
    ]
    group = decode(rows)
    result = project_haplotypes(group, "ACG", max_bases=12, max_configurations=2)
    assert result.pairs == (("ACTG", "AT"), ("ACTT", "AG"))
    assert project_haplotypes(group, "ACG", max_bases=11).reason == "base_limit"
    rows.append("1 11 . C T . PASS . GT 0/1")
    blocked = project_haplotypes(decode(rows), "ACG")
    assert (blocked.reason, blocked.record_index) == ("overlapping_records", 3)


def test_many_zero_rows_and_a_late_third_carried_copy():
    rows = []
    for i in range(2048):
        alt = f"{i:011b}".replace("0", "A").replace("1", "C")
        gt = "0/1" if i in {1, 2047} else "0/0"
        rows.append(f"1 10 . A {alt} . PASS . GT {gt}")
    result = project_haplotypes(decode(rows), "ACG", max_configurations=1, max_bases=26)
    assert result.pairs == (("A" * 10 + "CCG", "C" * 11 + "CG"),)
    for extra in ["1 10 . A G . PASS . GT 1/0", rows[0]]:
        group = decode([*rows, extra])
        blocked = project_haplotypes(group, "ACG")
        assert (blocked.reason, blocked.record_index) == ("overlapping_records", 2048)


def test_independent_split_sites_apply_configuration_limit_before_enumeration():
    rows = [
        f"1 {pos} . A {alt} . PASS . GT 0/1"
        for pos in range(10, 1034)
        for alt in ("G", "T")
    ]
    result = project_haplotypes(decode(rows, end=1033), "A" * 1024)
    assert (result.pairs, result.reason) == ((), "configuration_limit")
