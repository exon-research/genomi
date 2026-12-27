"""Reported copy relationships on synthetic, indexed VCF selections."""

import numpy as np
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


def test_implicit_numeric_and_missing_sets_in_selected_sample_order(tmp_path):
    path = indexed(
        tmp_path,
        "cohort",
        [
            "chr2 10 a A G,T . PASS . GT:PS 1|2:7 2|0:+007",
            "chr2 10 b A T . PASS . GT 0|1 1|0",
            "chr2 11 c G C . q10 . GT:FT 1|0:warn 1|0:PASS",
            "chr2 12 d A G . PASS . GT:PS 1|0:07 |0|1:7",
            "chr2 13 e T A . PASS . GT:PS 1|0:. 0|1",
            "chr2 14 f T A . PASS . GT:PSL 1|0 0|1:.,.",
            "chr2 15 g A C . PASS . GT:PS 1/0:7 0|1:8",
            "chr2 16 h A T . PASS . GT:PSL 1|0:7,. 0|1:7,.",
        ],
        names=("A", "B"),
        csi=True,
    )
    with GenotypePanel(path, genome_build="GRCh38", samples=["B", "A"]) as panel:
        p = panel.phase_blocks(2, batch_size=1)
        whole = panel.phase_blocks("chr2", batch_size=20)
    assert p.chrom == "chr2" and p.samples == ("B", "A")
    assert p.pos.tolist() == [10, 10, 11, 12, 13, 14, 15, 16]
    assert p.ids.tolist() == list("abcdefgh")
    assert (p.ref[0], p.alt[0]) == ("A", "G,T")
    assert p.gt[0].tolist() == [[2, 0], [1, 2]]
    assert p.phase[3].tolist() == [[1, 1], [-1, 1]]
    assert p.filters[2] == "q10" and p.field("FT")[2].tolist() == ["PASS", "warn"]
    assert p.field("PS")[4].tolist() == [None, "."]
    assert p.phased[6].tolist() == [True, False]
    np.testing.assert_array_equal(p.block, whole.block)
    np.testing.assert_array_equal(p.block[0], p.block[3])
    np.testing.assert_array_equal(p.block[1], p.block[2])
    assert (p.block[:4] >= 0).all() and np.unique(p.block[:4]).size == 4
    assert (p.offset[:4] == 0).all()
    assert (p.block[4:] == p.UNLINKED).all() and (p.offset[4:] == -1).all()


def test_late_homozygous_bridge_connects_selected_calls_only(tmp_path):
    path = indexed(
        tmp_path,
        "bridge",
        [
            "1 1 . C T . PASS . GT:PSL |0/1:a,.",
            "1 2 . A G . PASS . GT:PSL 0|1:b,.",
            "1 3 . A G . PASS . GT:PSL 0|1:.,b",
            "1 4 . G T . PASS . GT:PSL 1|1:a,b",
            "1 5 . C G . PASS . GT:PSL 1|0:b,a",
            "1 6 . C G . PASS . GT:PSL .|1:a,c",
            "1 7 . C G . PASS . GT:PSL 1|0:c,.",
        ],
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        p = panel.phase_blocks("1", batch_size=2)
        separate = panel.phase_blocks("1", positions=iter([2, 1, 2]))
    assert p.block[0, 0] >= 0 and (p.block[:5] == p.block[0, 0]).all()
    assert p.block[5:, 0].tolist() == [p.INCOMPLETE, p.UNLINKED]
    assert not p.phased[0, 0]  # The first copy alone has a PSL name.
    # Compare the ALT slots relative to the first call, independent of the
    # arbitrary choice of which copy to put first.
    het = [0, 1, 2, 4]
    slots = (p.gt[het, 0] == 1).argmax(axis=1)
    copies = slots ^ p.offset[het, 0]
    assert (copies == copies[0]).tolist() == [True, False, True, True]
    assert separate.pos.tolist() == [1, 2]
    assert (separate.block == p.UNLINKED).all()


def test_only_a_single_dot_is_a_missing_copy_label(tmp_path):
    path = indexed(
        tmp_path,
        "dots",
        [
            "1 1 . A G . PASS . GT:PSL:PSO 0|1:..,.:.,.",
            "1 2 . A G . PASS . GT:PSL 0|1:.,..",
            "1 3 . A G . PASS . GT:PSL 0|1:.,.",
            "1 4 . A G . PASS . GT:PSL:PSO 0|1:..,.:..,.",
        ],
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        p = panel.phase_blocks(1)
    assert p.block[0, 0] == p.block[1, 0] >= 0
    assert p.offset[0, 0] ^ p.offset[1, 0] == 1
    assert p.block[2:, 0].tolist() == [p.UNLINKED, p.UNSUPPORTED]


def test_conflict_follows_only_its_own_connected_component(tmp_path):
    labels = ["a,b", "b,c", "c,a", "d,e", "e,f", "f,g", "g,h", "h,a", "i,j", "j,i"]
    path = indexed(
        tmp_path,
        "contradiction",
        [
            f"1 {i} . A T . PASS . GT:PSL 0|1:{pair} 1|0:a,b"
            for i, pair in enumerate(labels, 1)
        ],
        names=("X", "Y"),
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        p = panel.phase_blocks(1, batch_size=1)
        partial = panel.phase_blocks(1, 4, 8)
    assert (p.block[:8, 0] == p.CONFLICT).all() and (p.offset[:8, 0] == -1).all()
    assert p.block[8, 0] == p.block[9, 0] >= 0
    assert p.offset[8, 0] ^ p.offset[9, 0] == 1
    assert (p.block[:, 1] == p.block[0, 1]).all() and p.block[0, 1] >= 0
    assert p.block[8, 0] != p.block[0, 1]
    assert (partial.block >= 0).all()


def test_independent_chains_keep_their_relative_order_across_late_merges(tmp_path):
    # Each pair of successive labels denotes opposite copies. Read disjoint
    # pairs first, then the edges that join them within each chain.
    order = [0, 2, 4, 6, 1, 5, 3]
    edges = [(group, i) for group in range(100) for i in order]
    path = indexed(
        tmp_path,
        "chains",
        [
            f"1 {pos} . A C . PASS . GT:PSL 0|1:{group}x{i},{group}x{i + 1}"
            for pos, (group, i) in enumerate(edges, 1)
        ],
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        p = panel.phase_blocks(1, batch_size=5)
    groups = p.block.reshape(100, -1)
    assert (groups >= 0).all() and np.unique(groups).size == 100
    assert (groups == groups[:, :1]).all()
    offsets = p.offset.reshape(100, -1)
    assert ((offsets ^ offsets[:, :1]) == np.array(order) % 2).all()


def test_mixed_ploidy_preserves_raw_evidence_and_rejects_unsupported_phase(tmp_path):
    path = indexed(
        tmp_path,
        "mixed",
        [
            "1 1 . A G . PASS . GT 1",
            "1 2 . A G . PASS . GT 1|1|0",
            "1 3 . A G . PASS . DP 12",
            "1 4 . A G,<NON_REF> . PASS . GT 1|2",
            "1 5 . A G . PASS . GT 0|.",
            "1 6 . A G . PASS . GT:PS 0|1:2147483648",
            "1 7 . A G . PASS . GT:PSL 0|1:a,a",
            "1 8 . A G . PASS . GT:PSL:PS 0|1:a,b:1",
            "1 9 . A G . PASS . GT:PSL:PSO 0|1:a,b:1,2",
            "1 10 . A G . PASS . GT:PSL 0|1:a",
        ],
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        p = panel.phase_blocks(1, batch_size=1)
        # Even later diploid batches must reserve three slots per call.
        with pytest.raises(ValueError, match="max_calls"):
            panel.phase_blocks(1, max_calls=14, batch_size=1)
    assert p.gt[:3, 0].tolist() == [[1, -2, -2], [1, 1, 0], [-2, -2, -2]]
    assert p.ploidy[:3, 0].tolist() == [1, 3, 0]
    assert p.field("DP")[2, 0] == "12"
    assert (
        p.block[:, 0].tolist()
        == [p.NON_DIPLOID] * 2 + [p.INCOMPLETE] * 3 + [p.UNSUPPORTED] * 5
    )
    assert (p.offset == -1).all()


def test_selection_limits_empty_results_and_ambiguous_aliases(tmp_path):
    path = indexed(
        tmp_path,
        "contigs",
        [
            "1 1 . C T . PASS . GT 1|0",
            "chr1 2 . C T . PASS . GT 0|1",
            "2 1 . C T . PASS . GT 1|0",
            "2 2 . C T . PASS . GT 0|1",
        ],
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        for bad in [0, -1, True, 0.5]:
            with pytest.raises(ValueError, match="max_calls"):
                panel.phase_blocks("2", max_calls=bad)
        with pytest.raises(ValueError, match="chromosome"):
            panel.phase_blocks(None)
        with pytest.raises(ValueError, match="aliases"):
            panel.phase_blocks("1")
        with pytest.raises(ValueError, match="max_calls"):
            panel.phase_blocks("2", max_calls=1)
        p = panel.phase_blocks("2", max_calls=np.int64(2))
        assert p.block[0, 0] == p.block[1, 0] >= 0
        for empty in [panel.phase_blocks(3), panel.phase_blocks(2, positions=[])]:
            assert empty.pos.shape == (0,)
            assert empty.gt.shape == (0, 1, 2)
            assert empty.block.shape == empty.offset.shape == (0, 1)
            assert empty.field("PS").shape == (0, 1)
    with pytest.raises(RuntimeError, match="with block"):
        panel.phase_blocks(2)


@pytest.mark.parametrize("fmt", ["GT", "GT:PS"])
def test_wide_call_is_bounded_before_padding(tmp_path, monkeypatch, fmt):
    wide = "|".join(["0"] * 1024)
    rows = [f"1 {i} . A G . PASS . {fmt}" + " 0|1" * 16 for i in range(1, 257)]
    rows[-1] = rows[-1].replace("0|1", wide, 1)
    path = indexed(tmp_path, "wide", rows, names=tuple(f"s{i}" for i in range(16)))
    allocate = np.full

    def bounded(shape, *args, **kwargs):
        if kwargs.get("dtype") == np.int32:
            # The last record would widen all 4,096 calls beyond two slots.
            assert shape[-1] <= 2
        return allocate(shape, *args, **kwargs)

    with GenotypePanel(path, genome_build="GRCh38") as panel:
        with monkeypatch.context() as patch:
            patch.setattr(np, "full", bounded)
            for size in (256, 1):
                with pytest.raises(ValueError, match="max_calls"):
                    panel.phase_blocks(1, batch_size=size, max_calls=4096)
        p = panel.phase_blocks(1, start=256, max_calls=8192)
        assert p.gt.shape == (1, 16, 1024) and p.block[0, 0] == p.NON_DIPLOID
