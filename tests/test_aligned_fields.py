"""Field, sample and allele identity across multi-sample indexed VCFs."""

import numpy as np
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


@pytest.fixture
def overlap(tmp_path):
    f = indexed(
        tmp_path,
        "f",
        [
            "1 3 . A G,C . low . GT:V:FT 2/2:1,.,5:low 0/2:9,8,6:. .:.:.",
            "1 4 . C T . PASS . GT:V 0|1:2 ./.:. 1/1:1",
            "1 4 . C T . PASS . GT:V 0|1:4 ./.:. 1/1:1",
            "1 5 . G C . . . GT:V 0/0:3 1/1:7 0/1:4",
            "1 5 . G A . PASS . GT:V 1|0:8 0/0:3 0/0:8",
            "1 6 . A T,<OTHER> . PASS . GT 1/1 1/1 0/0",
        ],
        names=("s", "t", "left"),
    )
    g = indexed(
        tmp_path,
        "g",
        [
            "chr1 3 . A C . PASS . GT:V:FT 1/1:8,7:PASS 0/0:1,2 0/1:9,.:x",
            "chr1 4 . C T . PASS . GT:V 1/1:7 0/0:6 0/1:5",
            "chr1 5 . G C . PASS . GT:V 1/1:8 0/0:10 0/1:5",
            "chr1 6 . A T . PASS . GT 0/0 0|1 1/1",
            "chr1 8 . G T . PASS . GT 0/1 0/0 1/1",
        ],
        names=("t", "right", "s"),
        csi=True,
    )
    with (
        GenotypePanel(f, genome_build="GRCh38") as x,
        GenotypePanel(g, genome_build="GRCh38") as y,
    ):
        yield {"a": x, "b": y}


def test_source_fields_match_dosage_axes_and_retain_original_list_order(overlap):
    (b,) = GenotypePanel.align(overlap, "1")
    assert b.shared_samples == ("s", "t")
    a, c = b["a"], b["b"]
    assert b.pos.tolist() == [3, 4, 5, 6]
    assert a.position_count.tolist() == [1, 2, 2, 1]
    assert a.biallelic.tolist() == [False, False, True, False]
    assert a.filters.tolist() == ["low", None, ".", "PASS"]
    assert c.biallelic.all()
    assert a.fields("FT", shared=True)["FT"].tolist() == [
        ["low", "."],
        [None, None],
        [None, None],
        [None, None],
    ]
    assert c.fields("V")["V"][0].tolist() == ["8,7", "1,2", "9,."]
    assert c.fields("V", shared=True)["V"][0].tolist() == ["9,.", "8,7"]
    vals = a.numeric_fields("V", shared=True)["V"]
    assert vals.lengths.tolist() == [[3, 3], [0, 0], [1, 1], [0, 0]]
    np.testing.assert_equal(vals.values[0], [[1, np.nan, 5], [9, 8, 6]])
    assert np.isnan(vals.values[1]).all()
    assert a.alt_index[0] == 2
    assert c.alt_index[0] == 1
    np.testing.assert_equal(
        c.numeric_fields("V", shared=True)["V"].values[0], [[9, np.nan], [8, 7]]
    )
    assert a.numeric_fields("V")["V"].lengths[0, 2] == 1
    assert a.fields("GT", shared=True)["GT"][1].tolist() == [None, None]


@pytest.mark.parametrize("size", [1, 2, 16])
def test_outer_missing_fields_and_numeric_budget(overlap, size):
    blocks = list(GenotypePanel.align(overlap, 1, join="outer", batch_size=size))
    assert np.concatenate([b.pos for b in blocks]).tolist() == [3, 3, 4, 5, 5, 6, 8]
    mapped = [b["a"] for b in blocks]
    assert np.concatenate([x.filters for x in mapped]).tolist() == [
        "low",
        "low",
        None,
        "PASS",
        ".",
        "PASS",
        None,
    ]
    values = [x.numeric_fields("V", shared=True)["V"] for x in mapped]
    assert np.vstack([v.lengths for v in values])[:, 0].tolist() == [
        3,
        3,
        0,
        1,
        1,
        0,
        0,
    ]
    absent = mapped[-1]
    assert absent.fields("V")["V"][-1].tolist() == [None, None, None]
    with pytest.raises(ValueError, match="max_bytes"):
        absent.numeric_fields("V", shared=True, max_bytes=1)
    with pytest.raises(ValueError):
        absent.fields("bad:name")
    with pytest.raises(ValueError):
        absent.numeric_fields("GT")
    with pytest.raises(ValueError):
        absent.fields("FT", shared=1)
    one = next(GenotypePanel.align(overlap, 1, batch_size=1))["a"]
    with pytest.raises(ValueError, match="max_bytes"):
        one.numeric_fields("V", shared=True, max_bytes=55)
    assert one.numeric_fields("V", shared=True, max_bytes=56)["V"].values.shape == (
        1,
        2,
        3,
    )


def test_empty_column_intersection_preserves_rows(tmp_path):
    f, g = [
        indexed(tmp_path, x, ["1 2 . A T . PASS . GT:DP 0/1:9"], names=(x,))
        for x in ("a", "b")
    ]
    with (
        GenotypePanel(f, genome_build="GRCh38") as a,
        GenotypePanel(g, genome_build="GRCh38") as b,
    ):
        (row,) = GenotypePanel.align({"a": a, "b": b}, 1)
        for x in row.sources.values():
            assert x.fields("DP", shared=True)["DP"].shape == (1, 0)
            assert x.numeric_fields("DP", shared=True)["DP"].values.shape == (1, 0, 1)
            assert x.numeric_fields("DP")["DP"].values[0, 0, 0] == 9


def test_projection_limits_validation_to_requested_shared_fields(tmp_path):
    clean = indexed(
        tmp_path, "core", ["1 1 . A T . PASS . GT:X 1/1:32 0/1:31"], names=("y", "z")
    )
    wide = indexed(
        tmp_path,
        "mixed",
        ["1 1 . A T,<NON_REF> . PASS . GT:X 1:21 0/1/2:bad 0/2:22 0:bad"],
        names=("z", "a", "y", "x"),
    )
    with (
        GenotypePanel(clean, genome_build="GRCh38") as one,
        GenotypePanel(wide, genome_build="GRCh38") as many,
    ):
        (b,) = GenotypePanel.align({"one": one, "many": many}, "1")
        a = b["many"]
        np.testing.assert_equal(a.dosage(shared=True), [[np.nan, 1]])
        np.testing.assert_equal(a.called_ploidy(shared=True), [[np.nan, 1]])
        np.testing.assert_equal(
            a.numeric_fields("X", shared=True, max_bytes=24)["X"].values, [[[22], [21]]]
        )
        assert a.fields("X", shared=True)["X"].tolist() == [["22", "21"]]
        with pytest.raises(ValueError, match="FORMAT/X"):
            a.numeric_fields("X")


@pytest.mark.parametrize("join", ["inner", "outer"])
def test_shared_selection_matches_fields_and_full_sample_order(overlap, join):
    # Compare with projections made after decoding by each individual accessor.
    sources = GenotypePanel.align(overlap, "1", join=join, batch_size=2)
    common = GenotypePanel.align(overlap, "1", join=join, shared=True, batch_size=2)
    for full, block in zip(sources, common, strict=True):
        assert block.shared_samples == ("s", "t")
        np.testing.assert_equal(block.pos, full.pos)
        np.testing.assert_equal(block.alt, full.alt)
        for name in overlap:
            actual, expected = block[name], full[name]
            assert actual.samples == block.shared_samples
            np.testing.assert_equal(actual.shared_columns, [0, 1])
            np.testing.assert_equal(actual.indices, expected.indices)
            np.testing.assert_equal(actual.match_count, expected.match_count)
            np.testing.assert_equal(actual.position_count, expected.position_count)
            np.testing.assert_equal(actual.dosage(), expected.dosage(shared=True))
            np.testing.assert_equal(
                actual.called_ploidy(), expected.called_ploidy(shared=True)
            )
            np.testing.assert_equal(
                actual.fields("FT")["FT"], expected.fields("FT", shared=True)["FT"]
            )
            obs = actual.numeric_fields("V")["V"]
            ref = expected.numeric_fields("V", shared=True)["V"]
            np.testing.assert_equal(obs.lengths, ref.lengths)
            np.testing.assert_equal(obs.values, ref.values)
            if expected.batch is None:
                assert actual.batch is None
            else:
                assert actual.batch.samples == block.shared_samples
                for field in ("GT", "V", "FT"):
                    np.testing.assert_equal(
                        actual.batch.field(field),
                        expected.batch.field(field)[:, expected.shared_columns],
                    )
                # Ploidy can be narrower when wide calls are excluded.
                n = actual.batch.gt.shape[-1]
                np.testing.assert_equal(
                    actual.batch.gt, expected.batch.gt[:, expected.shared_columns, :n]
                )
                np.testing.assert_equal(
                    actual.batch.phase,
                    expected.batch.phase[:, expected.shared_columns, :n],
                )
