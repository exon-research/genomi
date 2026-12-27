"""Public Python workflow for a local multi-sample, multi-ploidy VCF."""

import os
from pathlib import Path

import numpy as np
import pysam
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


@pytest.fixture
def cohort(tmp_path):
    return indexed(
        tmp_path,
        "local",
        [
            "chr2 10 a A G,C 60 PASS AN=5 GT 1|2 2/0 .|.",
            "chr2 11 b C . . q10 . GT:FT:DP 0/0:PASS:12 .:q10 0/.:.:.",
            "chr2 11 c C T . PASS AC=3 GT:PS:AD .:.:. 1|0:5:6,8 1/1:.:0,7",
            "chr2 19 d AC A . . . GT 0|1 1/1 1/0",
            "chr2 21 e A <DEL> . PASS END=24 DP 9 10 21",
            "chrM 2 f T A . PASS . GT 1 0 .",
        ],
        names=("A", "B", "C"),
        csi=True,
    )


@pytest.mark.parametrize("samples", [("C", "A", "B"), ("B",)])
def test_extract_format_fields_in_sample_order(cohort, samples):
    with GenotypePanel(cohort, genome_build="GRCh38", samples=samples) as panel:
        batch, mito = panel.batches()
    keys = ("DP", "FT", "GT", "AD", "PS", "GQ")
    fields = batch.fields(*keys)
    assert tuple(fields) == keys
    assert all(v.shape == batch.gt.shape[:2] for v in fields.values())
    for column, sample in enumerate(samples):
        assert (
            fields["GT"][:, column].tolist()
            == {
                "A": ["1|2", "0/0", ".", "0|1", None],
                "B": ["2/0", ".", "1|0", "1/1", None],
                "C": [".|.", "0/.", "1/1", "1/0", None],
            }[sample]
        )
        assert (
            fields["DP"][:, column].tolist()
            == {
                "A": [None, "12", None, None, "9"],
                "B": [None, None, None, None, "10"],
                "C": [None, ".", None, None, "21"],
            }[sample]
        )
    b = samples.index("B")
    assert fields["FT"][1, b] == "q10"
    assert fields["AD"][2, b] == "6,8"
    assert fields["PS"][2, b] == "5"
    assert fields["GQ"].tolist() == [[None] * len(samples) for _ in batch.pos]
    assert mito.fields("PS", "GT")["GT"][0, b] == "0"
    fields["GT"][0, b] = "changed"
    assert batch.field("GT")[0, b] == "2/0"


def test_format_positions_change_and_skip_unrequested_tail(tmp_path):
    src = indexed(
        tmp_path,
        "evidence",
        [
            "chr2 1 . A T . PASS . GT:DP:GQ:PL 0|1:8:19:4,0,3",
            "chr2 2 . A T . PASS . GT:GQ:DP:PL 0/0:50:9:0,5,30",
            "chr2 3 . A T . PASS . GT:DP:GQ:PL ./.:.",
            "chr2 4 . A T . PASS . . .",
            "chr2 5 . A T . PASS . DP:GQ:PL 0:0:.",
        ],
    )
    with GenotypePanel(src, genome_build="GRCh38") as panel:
        batch = next(panel.batches())
    values = batch.fields("GQ", "DP")
    assert values["GQ"][:, 0].tolist() == ["19", "50", None, None, "0"]
    assert values["DP"][:, 0].tolist() == ["8", "9", ".", None, "0"]
    assert batch.fields("GT", "AD")["GT"][:, 0].tolist() == [
        "0|1",
        "0/0",
        "./.",
        None,
        None,
    ]
    for keys in (
        (),
        ("DP", "DP"),
        ("",),
        ("GT:DP",),
        ("GT", "."),
        ("GT", "AD-1"),
        (["GT"],),
    ):
        with pytest.raises(ValueError):
            batch.fields(*keys)


def test_dosage_and_genotype_quality_are_separate(cohort):
    with GenotypePanel(cohort, genome_build="GRCh38") as panel:
        assert panel.samples == ("A", "B", "C")
        assert panel.genome_build == "GRCh38"
        assert panel.header_build == "GRCh38"
        assert panel.contigs == ("chr2", "chrM")
        first, second = panel.batches()
        assert not list(panel.batches("22"))
        assert not list(panel.batches(2, 20, 20))
        assert not list(panel.batches(2, 22, 24))
    assert first.chrom == "chr2"
    assert first.pos.tolist() == [10, 11, 11, 19, 21]
    assert first.ids.tolist() == list("abcde")
    assert first.ref.tolist() == ["A", "C", "C", "AC", "A"]
    assert first.alt.tolist() == ["G,C", ".", "T", "A", "<DEL>"]
    assert first.qual.tolist() == ["60", ".", ".", ".", "."]
    assert first.filters.tolist() == ["PASS", "q10", "PASS", ".", "PASS"]
    assert first.gt[0].tolist() == [[1, 2], [2, 0], [-1, -1]]
    assert first.phase[0].tolist() == [[-1, 1], [-1, 0], [-1, 1]]
    assert first.called[0].tolist() == [True, True, False]
    assert first.phased[0].tolist() == [True, False, True]
    assert first.field("FT")[1].tolist() == ["PASS", "q10", "."]
    assert first.field("DP")[1].tolist() == ["12", None, "."]
    assert first.field("AD")[2].tolist() == [".", "6,8", "0,7"]
    assert first.field("PS")[2].tolist() == [".", "5", "."]
    assert first.field("GT")[4].tolist() == [None] * 3
    assert first.ploidy[1].tolist() == [2, 1, 2]
    assert first.ploidy[4].tolist() == [0, 0, 0]
    np.testing.assert_equal(first.dosage()[0], [1, 0, np.nan])
    np.testing.assert_equal(first.dosage(2)[0], [1, 1, np.nan])
    np.testing.assert_equal(first.dosage(np.int64(0))[1], [2, np.nan, np.nan])
    assert np.isnan(first.dosage()[1]).all()
    assert np.isnan(first.dosage()[4]).all()
    assert np.isnan(first.dosage(2)[2:]).all()
    assert second.chrom == "chrM"
    assert second.gt.shape == (1, 3, 1)
    np.testing.assert_equal(second.dosage(), [[1, 0, np.nan]])


def test_subset_reorder_does_not_recompute_info_or_mutate_state(cohort):
    sample_order = ["C", "A"]
    panel = GenotypePanel(cohort, genome_build="GRCh38", samples=sample_order)
    sample_order.reverse()
    for _ in range(2):
        with panel:
            batches = panel.batches("2", 10, 11, batch_size=1)
            batch = next(batches)
            assert batch.samples == ("C", "A")
            assert batch.info.tolist() == ["AN=5"]
            assert batch.field("GT").tolist() == [[".|.", "1|2"]]
            nested = next(panel.batches("MT"))
            assert nested.field("GT").tolist() == [[".", "1"]]
            assert [b.ids[0] for b in batches] == ["b", "c"]
        with pytest.raises(RuntimeError, match="with block"):
            next(panel.batches())


def test_phasing_syntax_and_large_allele_indices(tmp_path):
    alt = ",".join(f"<X{i}>" for i in range(256))
    source = indexed(
        tmp_path,
        "variable",
        [
            f"1 2 b A {alt} . PASS . GT:PS |0/3|256|.:. 0/10:3",
            "1 3 c G T,C . PASS . GT 0|1|2 /1|2",
            "1 4 d G T,C . PASS . GT 0|1 ./2",
            "1 5 e C * . PASS . GT 1 0/0/0/0/1",
        ],
        names=("A", "B"),
    )
    with GenotypePanel(source, genome_build="GRCh38") as panel:
        (b,) = panel.batches(1)
    assert b.gt.shape == (4, 2, 5)
    assert b.gt[0].tolist() == [[0, 3, 256, -1, -2], [0, 10, -2, -2, -2]]
    assert b.phase[0].tolist() == [[1, 0, 1, 1, -2], [-1, 0, -2, -2, -2]]
    assert b.phased[1].tolist() == [True, False]
    assert b.ploidy.tolist() == [[4, 2], [3, 2], [2, 2], [1, 5]]
    assert b.called.tolist() == [
        [False, True],
        [True, True],
        [True, False],
        [True, True],
    ]
    np.testing.assert_equal(b.dosage(256)[0], [np.nan, 0])
    np.testing.assert_equal(b.dosage(1)[3], [1, 1])
    assert b.field("GT")[0, 0] == "|0/3|256|."


def test_agreement_with_separate_vcf_reader(cohort):
    with (
        GenotypePanel(cohort, genome_build="GRCh38", samples=["B", "A"]) as panel,
        pysam.VariantFile(str(cohort)) as f,
    ):
        expected = list(f)
        assert len(expected) == 6
        observed = 0
        for b in panel.batches(batch_size=2):
            for i, pos in enumerate(b.pos):
                r = expected[observed]
                observed += 1
                assert (b.chrom, pos, b.ids[i]) == (r.contig, r.pos, r.id)
                for j, name in enumerate(b.samples):
                    gt = r.samples[name].get("GT") or ()
                    assert b.ploidy[i, j] == len(gt)
                    assert [x for x in b.gt[i, j] if x != -2] == [
                        x if x is not None else -1 for x in gt
                    ]
        assert observed == len(expected)


@pytest.mark.parametrize(
    "fmt,raw",
    [
        ("GT", "3/0"),
        ("GT", "0|12"),
        ("GT", "0./"),
        ("GT", "-/1"),
        ("GT", "0//1"),
        ("GT", "00:"),
        ("GT:DP", "2/3:10"),
        ("GT:GT", "0/0:1/1"),
        ("DP:GT", "3:0/1"),
        ("GT", "0/0:6"),
        ("GT", "0+1"),
        ("GT", "/"),
        ("GT", "0|"),
    ],
)
def test_malformed_calls_rejected(tmp_path, fmt, raw):
    f = indexed(tmp_path, "bad", [f"1 1 . C A,G . . . {fmt} {raw}"])
    with GenotypePanel(f, genome_build="GRCh38") as p, pytest.raises(ValueError):
        next(p.batches())


def test_sample_number_is_checked_before_projection(tmp_path):
    f = indexed(tmp_path, "bad", ["1 1 . C A . . . GT 0/1 1/1"], names=("Only",))
    with (
        GenotypePanel(f, genome_build="GRCh38", samples=["Only"]) as p,
        pytest.raises(ValueError, match="sample count"),
    ):
        next(p.batches())


def test_validate_inputs_and_limits(cohort):
    for samples in ("A", [], ["A", "A"], ["UNKNOWN"], [""]):
        with (
            pytest.raises(ValueError),
            GenotypePanel(cohort, genome_build="GRCh38", samples=samples),
        ):
            pass
    with pytest.raises(ValueError), GenotypePanel(cohort, genome_build="GRCh37"):
        pass
    with GenotypePanel(cohort, genome_build="GRCh38") as p:
        for kwargs in (
            dict(start=3),
            dict(chrom=1, start=0),
            dict(chrom=2, start=5, end=4),
            dict(chrom=" "),
            dict(chrom=True),
            dict(batch_size=False),
            dict(batch_size=-1),
        ):
            with pytest.raises(ValueError):
                list(p.batches(**kwargs))
        b = next(p.batches())
        for bad in (False, -1, 1.5, "0"):
            with pytest.raises(ValueError):
                b.dosage(bad)
        for name in ("", ".", "GT:DP"):
            with pytest.raises(ValueError):
                b.field(name)


def test_recheck_index_and_vcf(cohort):
    index = Path(str(cohort) + ".csi")
    with GenotypePanel(cohort, genome_build="GRCh38") as p:
        batches = p.batches(batch_size=1)
        assert next(batches).ids.tolist() == ["a"]
        os.utime(index, ns=(1, 1))
        with pytest.raises(ValueError, match="changed"):
            next(batches)
    with (
        pytest.raises(ValueError, match="older"),
        GenotypePanel(cohort, genome_build="GRCh38"),
    ):
        pass
    with GenotypePanel(cohort, genome_build="GRCh38", allow_older_index=True) as p:
        with cohort.open("ab") as f:
            f.write(b"change")
        with pytest.raises(ValueError, match="changed"):
            next(p.batches())


def test_numpy_positions_feed_back_into_join_and_query(cohort):
    from genomi import Callsets

    with (
        GenotypePanel(cohort, genome_build="GRCh38") as p,
        Callsets(
            {"sample": cohort}, samples={"sample": "A"}, genome_build="GRCh38"
        ) as calls,
    ):
        b = next(p.batches(np.int64(2), batch_size=np.uint32(3)))
        pos = b.pos[0]
        observed = next(p.batches(b.chrom, pos, pos))
        assert observed.pos.tolist() == [10]
        assert calls.query(b.chrom, pos)["sample"]["records"][0]["genotype"] == "1|2"
        scan = next(calls.iter_alleles(np.uint64(2), pos, pos))
        assert scan["pos"] == 10
        site = {"chrom": b.chrom, "pos": pos, "ref": b.ref[0], "alt": "C"}
        joined = next(calls.join_sites([site]))
        assert joined["samples"]["sample"]["records"][0]["allele_counts"] == [0, 1, 1]


def test_utf8_header_and_observations(tmp_path):
    from genomi import Callsets

    path = indexed(
        tmp_path,
        "unicode",
        ["1 4 β C G . PASS NOTE=λ GT 0/1"],
        names=("样本",),
        build='GRCh38\n##FORMAT=<ID=GT,Number=1,Type=String,Description="Génotype">',
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        b = next(panel.batches())
        assert b.samples == ("样本",)
        assert b.ids.tolist() == ["β"]
        assert b.info.tolist() == ["NOTE=λ"]
    with Callsets({"a": path}, genome_build="GRCh38") as calls:
        r = calls.query(1, 4)["a"]["records"][0]
        assert (r["id"], r["info_raw"]) == ("β", "NOTE=λ")


@pytest.mark.parametrize(
    "meta",
    [
        "##assembly=GCF_000001405.40",
        "##genome_build=GRCh38",
        "##genome_build=GCA_000001405.15",
        "##assembly=file:///tmp/GRCh37.alt.fa\n##genome_build=hg38",
    ],
)
def test_explicit_assembly_without_a_recognized_reference(tmp_path, meta):
    path = indexed(
        tmp_path, "build", ["1 4 . C G . PASS . GT 0/1"], build="unknown.fa\n" + meta
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        assert panel.header_build == "GRCh38"
    with pytest.raises(ValueError), GenotypePanel(path, genome_build="GRCh37"):
        pass


@pytest.mark.parametrize(
    "label", ["GCF_000001405.41", "GCA_999999999.2", "GCF_000001405.25"]
)
def test_incompatible_or_unknown_assembly(tmp_path, label):
    path = indexed(
        tmp_path,
        "build",
        ["1 4 . C G . PASS . GT 0/1"],
        build="unknown.fa\n##assembly=" + label,
    )
    with pytest.raises(ValueError), GenotypePanel(path, genome_build="GRCh38"):
        pass


def test_preserve_raw_placeholders_without_assigning_dosage(tmp_path):
    f = indexed(
        tmp_path,
        "blocks",
        [
            "1 91 . A C,<NON_REF> . PASS . GT 0/2 0/0",
            "1 93 . C <*> . PASS . GT:DP 0/0:1 1/1:2",
            "1 97 . C * . PASS . GT 1/1 0/1",
        ],
        names=("A", "B"),
    )
    with GenotypePanel(f, genome_build="GRCh38") as p:
        (b,) = p.batches()
    assert b.gt[0, 0].tolist() == [0, 2]
    assert b.called.tolist() == [[False, True], [True, False], [True, True]]
    np.testing.assert_equal(b.dosage(), [[np.nan, 0], [0, np.nan], [2, 1]])
