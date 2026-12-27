"""Literal ALT and sample-axis comparisons across open VCF panels."""

import gc
import weakref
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


@pytest.mark.parametrize(
    "token",
    [
        "<NON_REF",
        "?",
        "<X>>",
        "[]",
        "GA[3:3]",
        "G.]",
        "<>",
        "T[1:x[",
        "T[<>:1[",
        "T[<ctg:1[",
        "T[ctg>:1[",
        "G]=bad:1]",
        "G[*bad:1[",
    ],
)
def test_invalid_sibling_allele_never_counts_as_zero_copies(tmp_path, token):
    x = indexed(tmp_path, "mix", [f"1 44 a A G,{token} . PASS . GT 2/2"])
    y = indexed(tmp_path, "base", ["1 44 b A G . PASS . GT 0/0"])
    with (
        GenotypePanel(x, genome_build="GRCh38") as a,
        GenotypePanel(y, genome_build="GRCh38") as b,
    ):
        with pytest.raises(ValueError, match="Invalid VCF REF or ALT"):
            next(a.batches())
        with pytest.raises(ValueError, match="Invalid VCF REF or ALT"):
            next(GenotypePanel.align({"a": a, "b": b}, "1"))


def test_valid_breakends_and_symbolic_tokens_keep_raw_gt_and_alt(tmp_path):
    tokens = [
        "<*>",
        "<NON_REF>",
        "<INS:ME:ALU>",
        "N",
        "*",
        "G.",
        ".A",
        "G]chr2:1]",
        "]chr2:0]G",
        "[2:201[GA",
        "GA[<scaffold>:20[",
        "GA[HLA:alt:3[",
        "C]scaffold=alt:100]",
    ]
    x = indexed(
        tmp_path,
        "symbol",
        [f"1 {i} a A G,{t} . PASS . GT 1/2" for i, t in enumerate(tokens, 1)],
    )
    y = indexed(
        tmp_path,
        "base",
        [f"1 {i} b A G . PASS . GT 0/1" for i in range(1, len(tokens) + 1)],
    )
    with (
        GenotypePanel(x, genome_build="GRCh38") as a,
        GenotypePanel(y, genome_build="GRCh38") as b,
    ):
        (block,) = GenotypePanel.align({"a": a, "b": b}, "1")
        aa = block["a"]
        assert aa.batch.alt.tolist() == ["G," + t for t in tokens]
        assert aa.batch.gt[:, 0].tolist() == [[1, 2]] * len(tokens)
        np.testing.assert_equal(
            aa.dosage()[:, 0], [np.nan, np.nan] + [1.0] * (len(tokens) - 2)
        )


def test_stream_intersection_skips_disjoint_positions_and_preserves_groups(tmp_path):
    rng = np.random.default_rng(417)
    keys = {}
    with ExitStack() as stack:
        panels = {}
        for i in range(4):
            pos = np.sort(rng.integers(1, 1200, 1400))
            path = indexed(
                tmp_path, f"sample{i}", [f"1 {p} . A C . PASS . GT 0/1" for p in pos]
            )
            panels[str(i)] = stack.enter_context(
                GenotypePanel(path, genome_build="GRCh38")
            )
            keys[str(i)] = {
                int(p): int(count)
                for p, count in zip(*np.unique(pos, return_counts=True), strict=True)
            }
        wanted = sorted(set.intersection(*(set(s) for s in keys.values())))
        blocks = list(GenotypePanel.align(panels, 1, batch_size=23))
        assert np.concatenate([b.pos for b in blocks]).tolist() == wanted
        for k, counts in keys.items():
            assert np.concatenate([b[k].match_count for b in blocks]).tolist() == [
                counts[p] for p in wanted
            ]
            np.testing.assert_equal(
                np.vstack([b[k].dosage() for b in blocks])[:, 0],
                [1 if counts[p] == 1 else np.nan for p in wanted],
            )


@pytest.mark.parametrize("csi", [True, False])
def test_nonpositive_telomere_does_not_mask_base_one(tmp_path, csi):
    row = "z 1 . A C . PASS . GT 0/1"
    x = indexed(tmp_path, "tel", ["z 0 . N .N . PASS . GT 0/1", row], csi=csi)
    y = indexed(tmp_path, "site", [row])
    with (
        GenotypePanel(x, genome_build="GRCh38") as a,
        GenotypePanel(y, genome_build="GRCh38") as b,
    ):
        (single,) = a.batches("z", positions=[1])
        assert single.pos.tolist() == [1]
        (block,) = GenotypePanel.align({"a": a, "b": b}, "z", positions=[1])
        assert block.pos.tolist() == [1]
        assert block["a"].match_count.tolist() == [1]


def test_abandoned_alignment_releases_position_input_after_panel_close(tmp_path):
    x, y = files(tmp_path)
    with GenotypePanel(x, genome_build="GRCh38") as a:
        with GenotypePanel(y, genome_build="GRCh38") as b:
            selection = np.array([4, 7, 15], dtype=np.int64)
            ref = weakref.ref(selection)
            stream = GenotypePanel.align(
                {"x": a, "y": b}, 1, positions=selection, batch_size=1
            )
            assert next(stream).pos.tolist() == [4]
            del selection
        gc.collect()
        assert ref() is None
        assert list(stream) == []


def test_selected_order_is_composed_across_headers_and_preserves_panel_state(tmp_path):
    x, y = files(tmp_path)
    with (
        GenotypePanel(x, genome_build="GRCh38", samples=["beta", "one", "alpha"]) as a,
        GenotypePanel(y, genome_build="GRCh38", samples=["two", "alpha", "beta"]) as b,
        GenotypePanel(x, genome_build="GRCh38", samples=["alpha", "beta"]) as c,
    ):
        sources = {"first": a, "second": b, "last": c}
        (block,) = GenotypePanel.align(sources, 1, positions=[4], shared=True)
        assert block.shared_samples == ("beta", "alpha")
        assert block["first"].batch.field("GT")[0].tolist() == ["2/2", "0|2"]
        assert block["second"].batch.field("GT")[0].tolist() == ["1/1", "1|0"]
        for name in sources:
            assert block[name].samples == block.shared_samples
            np.testing.assert_equal(block[name].dosage(), [[0, 0], [2, 1]])
        assert a.samples == ("beta", "one", "alpha")
        assert b.samples == ("two", "alpha", "beta")
        assert c.samples == ("alpha", "beta")
        assert next(b.batches(1)).field("GT")[0].tolist() == ["0/1", "1|0", "1/1"]


def test_shared_selection_requires_an_explicit_boolean_and_some_overlap(tmp_path):
    x, y = files(tmp_path)
    with (
        GenotypePanel(x, genome_build="GRCh38", samples=["one"]) as a,
        GenotypePanel(y, genome_build="GRCh38", samples=["two"]) as b,
    ):
        sources = {"a": a, "b": b}
        with pytest.raises(ValueError, match="No common sample"):
            list(GenotypePanel.align(sources, 1, shared=True))
        with pytest.raises(ValueError, match="boolean"):
            list(GenotypePanel.align(sources, 1, shared="false"))
        assert next(GenotypePanel.align(sources, 1)).shared_samples == ()


def test_unshared_alleles_do_not_affect_decode_or_shape(tmp_path):
    x = indexed(tmp_path, "x", ["1 1 . G A . PASS . GT 0/1 0/0/1/0"], names=("s", "q"))
    y = indexed(tmp_path, "y", ["1 1 . G A . PASS . GT 0|1"], names=("s",))
    with (
        GenotypePanel(x, genome_build="GRCh38") as a,
        GenotypePanel(y, genome_build="GRCh38") as b,
    ):
        (block,) = GenotypePanel.align({"a": a, "b": b}, 1, shared=True)
        assert block["a"].batch.gt.shape == (1, 1, 2)
        assert block["b"].batch.phased.tolist() == [[True]]
        assert next(a.batches(1)).gt.shape == (1, 2, 4)
