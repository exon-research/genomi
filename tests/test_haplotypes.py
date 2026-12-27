"""Local, conditional sequence projections on explicitly supplied VCF observations."""

import copy
import itertools
import random

import pytest

from genomi import Callsets, project_haplotypes
from tests.test_callsets import indexed


def window(tmp_path, rows, *, length=3, name="s"):
    path = indexed(tmp_path, name, rows)
    with Callsets({"s": path}, genome_build="GRCh38") as callsets:
        return callsets.query("1", 10, 9 + length)["s"]


def test_combine_alternate_encodings_only_if_phase_allows(tmp_path):
    paths = {
        "joint": indexed(tmp_path, "joint", ["1 10 . AC TG . PASS . GT 0/1"]),
        "split": indexed(
            tmp_path,
            "split",
            [
                "chr1 10 . A G,T . PASS . GT:PS 2|0:1",
                "chr1 11 . C G . PASS . GT:PS 1|0:1",
            ],
            csi=True,
        ),
        "other": indexed(
            tmp_path,
            "other",
            ["1 10 . A T . PASS . GT 1|0", "1 11 . C G . PASS . GT 0|1"],
        ),
        "unknown": indexed(
            tmp_path,
            "unknown",
            ["1 10 . A T . PASS . GT:PS 1|0:1", "1 11 . C G . PASS . GT:PS 1|0:2"],
        ),
    }
    with Callsets(paths, genome_build="GRCh38") as callsets:
        (row,) = callsets.join_sites([{"chrom": "1", "pos": 10, "end": 12}])
    groups = row["samples"]
    before = copy.deepcopy(groups)
    projections = {
        key: project_haplotypes(value, "act") for key, value in groups.items()
    }
    assert groups == before
    assert projections["joint"] == projections["split"]
    assert projections["joint"].pairs == (("ACT", "TGT"),)
    assert projections["other"].pairs == (("AGT", "TCT"),)
    assert projections["unknown"].pairs == (("ACT", "TGT"), ("AGT", "TCT"))


def test_shifted_repeat_indels_and_explicit_reference(tmp_path):
    for p in (10, 11):
        group = window(tmp_path, [f"1 {p} . AA A . PASS . GT 0/1"], name=str(p))
        assert project_haplotypes(group, "AAA").pairs == (("AA", "AAA"),)
    ref = window(tmp_path, ["1 11 . A G . PASS . GT 0/0"])
    assert project_haplotypes(ref, "CAT").pairs == (("CAT", "CAT"),)
    both = window(
        tmp_path,
        ["1 10 . CA C . PASS . GT 0/1", "1 12 . T TG . PASS . GT 1/1"],
        name="indel",
    )
    assert project_haplotypes(both, "CAT").pairs == (("CATG", "CTG"),)


def test_named_copies_cross_a_homozygous_bridge(tmp_path):
    group = window(
        tmp_path,
        [
            "1 10 . A G . PASS . GT:PSL |0/1:a,.",
            "1 11 . C T . PASS . GT:PSL 1|1:a,b",
            "1 12 . T C . PASS . GT:PSL 0|1:b,.",
        ],
    )
    assert project_haplotypes(group, "ACT").pairs == (("ATC", "GTT"),)


def test_impossible_phase_cycle(tmp_path):
    group = window(
        tmp_path,
        [
            f"1 {10 + i} . A T . PASS . GT:PSL 0|1:{psl}"
            for i, psl in enumerate(("a,b", "b,c", "c,a"))
        ],
    )
    result = project_haplotypes(group, "AAA")
    assert (result.reason, result.pairs) == ("inconsistent_phase", ())


def test_includes_filtered_observations_without_implying_pass(tmp_path):
    group = window(
        tmp_path,
        [
            "1 10 . A G . q8 . GT 0/1",
            "1 11 . A C . PASS . GT:FT 1/1:warn",
            "1 12 . A G . . . GT:FT 1/1",
        ],
    )
    group["records"].reverse()
    projected = project_haplotypes(group, "AAA")
    assert projected.unverified_filters == (0, 1, 2)
    assert projected.pairs == (("ACG", "GCG"),)
    assert group["records"][0]["pos"] == 12


@pytest.mark.parametrize(
    "fmt,gt,count",
    [
        ("GT", "0|1", 1),
        ("GT:PS", "0|1:42", 1),
        ("GT:PS", "0|1:.", 2),
        ("GT:PS", "0|1", 2),
        ("GT:PS", "0/1:42", 2),
        ("GT", "0/1", 2),
        ("GT:PSL", "0|1:.,.", 2),
        ("GT:PSL", "0|1:.,x", 1),
        ("GT:PSL:PSO", "0|1:..,.:.,.", 1),
    ],
)
def test_independent_or_linked(tmp_path, fmt, gt, count):
    group = window(tmp_path, [f"1 {i} . A G . PASS . {fmt} {gt}" for i in (10, 12)])
    assert len(project_haplotypes(group, "AAA").pairs) == count


@pytest.mark.parametrize(
    "record,reason",
    [
        ("1 9 . AA A . PASS . GT 0/1", "crosses_boundary"),
        ("1 12 . AA A . PASS . GT 0/1", "crosses_boundary"),
        ("1 10 . G T . PASS . GT 0/1", "reference_mismatch"),
        ("1 11 . A <NON_REF> . PASS END=12 GT 0/0", "nonliteral_span"),
        ("1 11 . A T . PASS . GT ./1", "incomplete_call"),
        ("1 11 . A T . PASS . GT 1", "not_diploid"),
        ("1 11 . A T . PASS . GT 1/1/0", "not_diploid"),
        ("1 11 . A *,G . PASS . GT 1/2", "nonliteral_allele"),
        ("1 11 . A T . PASS . GT:PS 1|0:x", "unsupported_phase"),
        ("1 11 . A T . PASS . GT:PSL:PSO 1|0:z,.:4,.", "unsupported_phase"),
        ("1 11 . A T . PASS . GT:PSL:PSO 1|0:z,.:..,.", "unsupported_phase"),
        ("1 11 . A T . PASS . GT:PSL:PS 1|0:z,.:4", "unsupported_phase"),
    ],
)
def test_abstain_on_entire_window(tmp_path, record, reason):
    group = window(tmp_path, [record])
    res = project_haplotypes(group, "AAA")
    assert (res.reason, res.record_index, res.pairs) == (reason, 0, ())


def test_wrong_interval_and_empty_inputs(tmp_path):
    group = window(tmp_path, ["1 21 . A C . PASS . GT 0/1"])
    assert (
        project_haplotypes(group, "AAA").reason,
        project_haplotypes(group, "AAA").pairs,
    ) == ("no_records", ())
    for reference in ["", "AA", "AAAN", "AAA ", "RAT", None]:
        with pytest.raises(ValueError):
            project_haplotypes(group, reference)
    other = window(tmp_path, ["2 10 . A T . PASS . GT 0/1"], name="c")
    assert project_haplotypes(other, "AAA").reason == "contig_not_indexed"


def test_overlap_including_a_duplicate_never_applies_twice(tmp_path):
    group = window(
        tmp_path, ["1 10 . AA A . PASS . GT 0/1", "1 11 . A C . PASS . GT 1/0"]
    )
    assert project_haplotypes(group, "AAA").reason == "overlapping_records"
    group["records"] = [group["records"][0]] * 2
    assert project_haplotypes(group, "AAA").record_index == 1


def test_limits_apply_to_all_configurations_and_both_copies(tmp_path):
    group = window(tmp_path, [f"1 {i} . A AT . PASS . GT 0/1" for i in range(10, 13)])
    for k in ("max_configurations", "max_bases"):
        for bad in [0, True, 1.5]:
            with pytest.raises(ValueError):
                project_haplotypes(group, "AAA", **{k: bad})
    assert (
        project_haplotypes(group, "AAA", max_configurations=3).reason
        == "configuration_limit"
    )
    assert project_haplotypes(group, "AAA", max_bases=35).reason == "base_limit"
    assert (
        len(project_haplotypes(group, "AAA", max_configurations=4, max_bases=36).pairs)
        == 4
    )


def test_compare_to_all_orientations_for_reordered_blocks(tmp_path):
    rand = random.Random(71)
    lines = []
    for i in range(96):
        pos = 10 + 6 * i
        for j in range(6):
            gt = rand.choice(["0/1", "1|2", "1|0", "0|2", "2/1", "2|2"])
            ps = rand.choice([".", "8", "9"])
            lines.append(f"1 {pos + j} . A C,T . PASS . GT:PS {gt}:{ps}")
    path = indexed(tmp_path, "multiple", lines)
    with Callsets({"s": path}, genome_build="GRCh38") as panel:
        for i in range(96):
            pos = 10 + 6 * i
            g = panel.query(1, pos, pos + 5)["s"]
            expect = set()
            for bits in itertools.product(range(2), repeat=6):
                orientations = {}
                left, right = [], []
                for row, bit in zip(g["records"], bits, strict=True):
                    sample = row["sample"]
                    ps, gt = sample["PS"], sample["GT"]
                    if (
                        ps != "."
                        and "|" in gt
                        and orientations.setdefault(ps, bit) != bit
                    ):
                        break
                    left.append("ACT"[int(gt[2 * bit])])
                    right.append("ACT"[int(gt[2 - 2 * bit])])
                else:
                    expect.add(tuple(sorted(("".join(left), "".join(right)))))
            assert project_haplotypes(g, "A" * 6).pairs == tuple(sorted(expect))


def test_missing_coordinates_stay_unresolved(tmp_path):
    path = indexed(tmp_path, "unplaced", ["1 10 . A T . PASS . GT 1/1"])
    with Callsets({"s": path}, genome_build="GRCh38") as panel:
        (row,) = panel.join_sites([{"chrom": "1", "pos": "."}])
    res = project_haplotypes(row["samples"]["s"], "A")
    assert (res.reason, res.pairs) == ("missing_coordinates", ())


@pytest.mark.parametrize(
    "build,chrom,last",
    [
        ("GRCh37", "chr1", 249250621),
        ("GRCh38", "1", 248956422),
        ("GRCh37", "X", 155270560),
        ("GRCh38", "chrY", 57227415),
    ],
)
def test_assembly_limits_without_header_lengths(tmp_path, build, chrom, last):
    path = indexed(
        tmp_path, "bounds", [f"{chrom} {last} . A T . PASS . GT 0/1"], build=build
    )
    with Callsets({"s": path}, genome_build=build) as calls:
        exact = calls.query(chrom, last)["s"]
        partial = calls.query(chrom, last, last + 1)["s"]
        outside = calls.query(chrom, last + 1)["s"]
    assert project_haplotypes(exact, "A").pairs == (("A", "T"),)
    assert partial["records"] == exact["records"]
    assert project_haplotypes(partial, "AA").reason == "outside_assembly_contig"
    assert outside["coverage_state"] == "out_of_scope_for_input"


def test_padded_integer_alleles_keep_their_copy_order(tmp_path):
    group = window(
        tmp_path,
        [
            "1 10 . A C . PASS . GT:PS 00000000000|1:7",
            "1 11 . A G . PASS . GT:PS 000000000001|0:7",
        ],
    )
    assert project_haplotypes(group, "AAA").pairs == (("AGA", "CAA"),)
