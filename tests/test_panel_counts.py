"""Dosage and ploidy on the aligned and original genotype axes."""

import numpy as np
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


@pytest.mark.parametrize("copies", [1, 2, 3, 4, 5, 257])
def test_counts_preserve_padding_dots_and_each_unresolved_allele(tmp_path, copies):
    def ending(allele):
        return "|".join(["4"] * (copies - 1) + [allele])

    names = ("many", "one", "dot", "first", "second", "symbol")
    other = indexed(
        tmp_path,
        "other",
        [
            "1 1 . A T,C . PASS . GT 0 0 0 0 0",
            "1 2 . A G . PASS . GT 0 0 0 0 0",
            "1 3 . A G . PASS . GT 0 0 0 0 0",
        ],
        names=("symbol", "second", "dot", "one", "many"),
    )
    calls = " ".join([ending("4"), "2", ending("."), "1", ending("3"), "5"])
    source = indexed(
        tmp_path,
        "source",
        [
            f"1 1 . A <NON_REF>,T,<*>,C,<DEL> . PASS . GT {calls}",
            "1 2 . A G,<NON_REF> . PASS . GT 1 2 0 1 . 0",
            "1 3 . A G . PASS . DP 9 9 9 9 9 9",
        ],
        names=names,
    )
    with (
        GenotypePanel(other, genome_build="GRCh38") as a,
        GenotypePanel(source, genome_build="GRCh38") as b,
    ):
        (block,) = GenotypePanel.align({"a": a, "b": b}, "1")
    view = block["b"]
    assert block.alt.tolist() == ["C", "T", "G", "G"]
    assert view.alt_index.tolist() == [4, 2, 1, 1]
    nan = np.nan
    dosage = np.array(
        [
            [copies, 0, nan, nan, nan, 0],
            [0, 1, nan, nan, nan, 0],
            [1, nan, 0, 1, nan, 0],
            [nan] * 6,
        ]
    )
    ploidy = np.array(
        [
            [copies, 1, nan, nan, nan, 1],
            [copies, 1, nan, nan, nan, 1],
            [1, nan, 1, 1, nan, 1],
            [nan] * 6,
        ]
    )
    for method, expected in [(view.dosage, dosage), (view.called_ploidy, ploidy)]:
        np.testing.assert_array_equal(method(), expected, strict=True)
        np.testing.assert_array_equal(
            method(shared=True), expected[:, [5, 4, 2, 1, 0]], strict=True
        )

    batch = view.batch
    np.testing.assert_array_equal(batch.called, ~np.isnan(ploidy), strict=True)
    np.testing.assert_array_equal(
        batch.ploidy[0],
        np.array([copies, 1, copies, 1, copies, 1], dtype=np.intp),
        strict=True,
    )
    np.testing.assert_array_equal(batch.dosage(4)[0], dosage[0], strict=True)
    np.testing.assert_array_equal(batch.dosage(2)[1], dosage[1], strict=True)
    np.testing.assert_array_equal(batch.dosage(0)[2], [0, nan, 1, 0, nan, 1])
    assert batch.ploidy[3].tolist() == [0] * 6


def test_counts_read_the_current_batch_and_return_independent_arrays(tmp_path):
    source = indexed(tmp_path, "one", ["1 1 . A C,T . PASS . GT 1/2"])
    with GenotypePanel(source, genome_build="GRCh38") as panel:
        (block,) = GenotypePanel.align({"a": panel, "b": panel}, "1")
    view = block["a"]
    dosage = view.dosage()
    ploidy = view.called_ploidy()
    dosage[:] = 99
    ploidy[:] = 0
    np.testing.assert_equal(view.dosage(), [[1], [1]])
    np.testing.assert_equal(view.called_ploidy(), [[2], [2]])
    view.batch.gt[0, 0] = [1, -2]
    view.batch.gt[1, 0] = [-1, 2]
    np.testing.assert_equal(view.dosage(), [[1], [np.nan]])
    np.testing.assert_equal(view.called_ploidy(), [[1], [np.nan]])
