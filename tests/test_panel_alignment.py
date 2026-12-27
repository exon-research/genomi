"""Literal ALT and sample-axis comparisons across open VCF panels."""

from contextlib import ExitStack

import numpy as np
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


def files(root):
    x = indexed(
        root,
        "x",
        [
            "1 4 a T A,G 45 PASS . GT:PS 0|2:6 2/2:. ./1:.",
            "1 7 b G C 10 low . GT 0/1 1 0/0/1",
            "1 7 c G C 20 PASS . GT 1/1 1 0/0/1",
            "1 8 d A T 35 PASS . GT 0/1 1 0/0/1",
            "1 9 e A <DEL> . PASS END=30 GT 1/1 0/1 0/0",
            "1 15 f c t,<NON_REF> . . . GT 1/2 0/1 1|1",
        ],
        names=("alpha", "beta", "one"),
    )
    y = indexed(
        root,
        "y",
        [
            "chr1 4 yy T G,A . . . GT 0/1 1/1 1|0",
            "chr1 7 yz G C . PASS . GT 0/1 . 0/0",
            "chr1 8 yz A C . PASS . GT 1/1 0/0 1/1",
            "chr1 11 yz A C 2 fail . GT 0/1 . 1/1",
            "chr1 15 yz C T . PASS . GT 0/1 1/1 0/1",
        ],
        names=("two", "beta", "alpha"),
        csi=True,
    )
    return x, y


@pytest.fixture
def panels(tmp_path):
    x, y = files(tmp_path)
    with (
        GenotypePanel(x, genome_build="GRCh38") as a,
        GenotypePanel(y, genome_build="GRCh38") as b,
    ):
        yield {"a": a, "b": b}


def test_allele_order_sample_order_and_original_phase(panels):
    (block,) = GenotypePanel.align(panels, 1)
    assert block.chrom == "1"
    assert block.pos.tolist() == [4, 4, 7, 15]
    assert block.ref.tolist() == ["T", "T", "G", "C"]
    assert block.alt.tolist() == ["A", "G", "C", "T"]
    assert block.shared_samples == ("alpha", "beta")
    x, y = block["a"], block["b"]
    assert x.alt_index.tolist() == [1, 2, 1]
    assert y.alt_index.tolist() == [2, 1, 1, 1]
    assert x.indices.tolist() == [0, 1, 3]
    assert x.match_count.tolist() == [1, 1, 2, 1]
    assert x.shared_columns.tolist() == [0, 1]
    assert y.shared_columns.tolist() == [2, 1]
    expected = [[0, 0], [1, 2], [np.nan, np.nan], [np.nan, 1]]
    np.testing.assert_equal(x.dosage(shared=True), expected)
    np.testing.assert_equal(
        y.dosage(shared=True), [[0, 0], [1, 2], [0, np.nan], [1, 2]]
    )
    np.testing.assert_equal(
        x.called_ploidy(shared=True), [[2, 2], [2, 2], [np.nan, np.nan], [np.nan, 2]]
    )
    np.testing.assert_equal(x.dosage()[:, 2], [np.nan, np.nan, np.nan, 2])
    assert x.batch.field("PS")[:, 0].tolist() == ["6", "6", None]
    assert x.batch.phased[:, 0].tolist() == [True, True, False]
    assert y.batch.chrom == "chr1"
    assert y.batch.filters.tolist() == [".", ".", "PASS", "PASS"]


@pytest.mark.parametrize("size", [1, 2, 3, 5, 256])
def test_union_does_not_synthesize_reference_or_resolve_duplicate_records(panels, size):
    parts = list(GenotypePanel.align(panels, "chr1", join="outer", batch_size=size))
    assert all(1 <= len(b.pos) <= size for b in parts)
    assert np.concatenate([b.pos for b in parts]).tolist() == [4, 4, 7, 8, 8, 11, 15]
    assert np.concatenate([b["a"].position_count for b in parts]).tolist() == [
        1,
        1,
        2,
        1,
        1,
        0,
        1,
    ]
    assert np.concatenate([b["b"].match_count for b in parts]).tolist() == [
        1,
        1,
        1,
        1,
        0,
        1,
        1,
    ]
    a = np.vstack([b["a"].dosage() for b in parts])
    np.testing.assert_equal(
        a[2:6], [[np.nan] * 3, [np.nan] * 3, [1, 1, 1], [np.nan] * 3]
    )
    np.testing.assert_equal(
        np.vstack([b["a"].called_ploidy() for b in parts])[4], [2, 1, 3]
    )
    for b in parts:
        for label in panels:
            s = b[label]
            if s.batch is None:
                assert not len(s.indices) and np.isnan(s.dosage()).all()
            else:
                assert s.batch.pos.tolist() == b.pos[s.indices].tolist()
    assert parts[-1]["a"].samples == ("alpha", "beta", "one")


def test_reordered_columns_aliases_empty_intersection_and_multiple_readers(tmp_path):
    x, y = files(tmp_path)
    with ExitStack() as stack:
        panels = {
            str(i): stack.enter_context(
                GenotypePanel(path, genome_build="GRCh38", samples=sel)
            )
            for i, (path, sel) in enumerate(
                [(x, ["one", "alpha"]), (y, ["beta", "two"]), (x, ["alpha", "beta"])]
            )
        }
        (b,) = GenotypePanel.align(panels, "1", positions=iter([15, 4, 15, 14]))
        assert b.shared_samples == ()
        assert b.pos.tolist() == [4, 4, 15]
        assert b["0"].dosage(shared=True).shape == (3, 0)
        assert b["0"].batch.samples == ("one", "alpha")
        np.testing.assert_equal(b["1"].dosage(), [[0, 0], [2, 1], [2, 1]])
        np.testing.assert_equal(b["2"].dosage(), [[0, 0], [1, 2], [np.nan, 1]])
        assert list(GenotypePanel.align(panels, "chr1", positions=[])) == []
        assert list(GenotypePanel.align(panels, 22)) == []


def test_cursor_lifetime_reentrancy_and_changed_inputs(panels):
    stream = GenotypePanel.align(panels, 1, batch_size=1)
    assert next(stream).alt.tolist() == ["A"]
    assert next(panels["b"].batches("chr1", 11, 11)).ids.tolist() == ["yz"]
    assert next(GenotypePanel.align(panels, 1, 15, 15)).pos.tolist() == [15]
    assert next(stream).alt.tolist() == ["G"]
    with panels["b"]._file.open("ab") as f:
        f.write(b"X")
    with pytest.raises(ValueError, match="changed"):
        next(stream)


def test_early_exit_closes_the_alignment_on_either_panel(tmp_path):
    x, y = files(tmp_path)
    with GenotypePanel(x, genome_build="GRCh38") as a:
        with GenotypePanel(y, genome_build="GRCh38") as b:
            stream = GenotypePanel.align({"a": a, "b": b}, 1, batch_size=1)
            assert next(stream).pos.tolist() == [4]
        assert list(stream) == []
        assert next(a.batches(1, 8, 8)).filters.tolist() == ["PASS"]


@pytest.mark.parametrize(
    "options",
    [
        {"join": "left"},
        {"batch_size": 0},
        {"batch_size": True},
        {"batch_size": 1.5},
        {"start": 0},
        {"end": 10, "positions": [11]},
        {"positions": {"1": [1]}},
    ],
)
def test_invalid_request(panels, options):
    with pytest.raises(ValueError):
        list(GenotypePanel.align(panels, 1, **options))


def test_invalid_panels_alias_collision_and_alleles(tmp_path):
    x, y = files(tmp_path)
    z = indexed(tmp_path, "z", ["1 4 z T G . . . GT 0/0"], build="GRCh37")
    bad = indexed(tmp_path, "bad", ["1 4 z T G,G . PASS . GT 0/1"])
    amb = indexed(
        tmp_path, "amb", ["1 4 z T G . PASS . GT 0/1", "chr1 5 z T A . PASS . GT 0/1"]
    )
    with GenotypePanel(x, genome_build="GRCh38") as a:
        with pytest.raises(ValueError, match="named"):
            list(GenotypePanel.align({"one": a}, 1))
        with pytest.raises(RuntimeError, match="with block"):
            list(
                GenotypePanel.align(
                    {"x": a, "y": GenotypePanel(y, genome_build="GRCh38")}, 1
                )
            )
        for path, build, message in [
            (z, "GRCh37", "same genome build"),
            (bad, "GRCh38", "distinct literal"),
            (amb, "GRCh38", "aliases"),
        ]:
            with (
                GenotypePanel(path, genome_build=build) as other,
                pytest.raises(ValueError, match=message),
            ):
                list(GenotypePanel.align({"x": a, "other": other}, 1))
