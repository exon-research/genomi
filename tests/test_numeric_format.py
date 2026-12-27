"""Numeric sample arrays must retain field and component positions across scripts."""

import hashlib
import json

import numpy as np
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


@pytest.fixture
def panel(tmp_path):
    file = indexed(
        tmp_path,
        "calls",
        [
            "1 12 a A C . PASS . GT:Z:DP:FT 0/1:6,8:0:q 0/0:.:21:PASS ./.:3,7:.:q",
            "1 13 b G T,A . Low . GT:DP:Z 0/2:9:6,.,3 .:.:bad 2/1:.:.,0,3",
            "1 13 c G T . . . GT:Z:DP .:9.5 1/. 0",
            "1 14 d C . . . . Z:DP -3e-2:8 . .5:+3",
            "1 15 e T A . . . GT 0|1 0 1/.",
        ],
        names=("A", "B", "C"),
    )
    with GenotypePanel(file, genome_build="GRCh38", samples=["C", "A"]) as selected:
        yield selected


def test_lists_in_source_order_retain_missing_components(panel):
    (batch,) = panel.batches()
    d = batch.numeric_fields("Z", "DP", "unseen")
    assert tuple(d) == ("Z", "DP", "unseen")
    field = d["Z"]
    assert field.values.dtype == np.float64
    assert field.values.shape == (5, 2, 3)
    assert field.lengths.tolist() == [[2, 2], [3, 3], [0, 1], [1, 1], [0, 0]]
    nan = np.nan
    np.testing.assert_equal(
        field.values,
        [
            [[3, 7, nan], [6, 8, nan]],
            [[nan, 0, 3], [6, nan, 3]],
            [[nan, nan, nan], [9.5, nan, nan]],
            [[0.5, nan, nan], [-0.03, nan, nan]],
            [[nan, nan, nan], [nan, nan, nan]],
        ],
    )
    assert d["DP"].values.shape == (5, 2, 1)
    assert d["DP"].lengths.tolist() == [[1, 1], [1, 1], [0, 0], [1, 1], [0, 0]]
    np.testing.assert_equal(
        d["DP"].values[..., 0], [[nan, 0], [nan, 9], [nan, nan], [3, 8], [nan, nan]]
    )
    assert not d["unseen"].lengths.any()
    assert np.isnan(d["unseen"].values).all()
    field.values[1, 0, 0] = 0
    assert batch.field("Z")[1, 0] == ".,0,3"
    assert np.isnan(batch.numeric_fields("Z")["Z"].values[1, 0, 0])


def test_shape_limit_applies_to_total_and_padding(panel):
    (batch,) = panel.batches()
    size = 5 * 2 * ((3 + 1) * 8 + 2 * 4)
    d = batch.numeric_fields("Z", "DP", max_bytes=size)
    assert sum(v.lengths.nbytes + v.values.nbytes for v in d.values()) == size
    for limit in [size - 1, 0, True, 5.5]:
        with pytest.raises(ValueError, match="max_bytes"):
            batch.numeric_fields("Z", "DP", max_bytes=limit)


@pytest.mark.parametrize("size", [1, 3, 100])
@pytest.mark.parametrize("matrices", [[], ["dosage", "gt"], None])
def test_shared_files_match_live_fields(tmp_path, panel, size, matrices):
    (batch,) = panel.batches()
    keys = ["DP", "Z", "unseen"]
    decoded = batch.numeric_fields(*keys)
    with panel.arrays(
        workspace=tmp_path, batch_size=size, matrices=matrices, numeric_fields=keys
    ) as folder:
        receipt = json.loads((folder / "manifest.json").read_text())
        assert list(receipt["numeric_fields"]) == keys
        assert (folder / "gt.npy").exists() is bool(matrices is None or matrices)
        assert ".,0,3" in (folder / "format.tsv").read_text()
        for key, d in decoded.items():
            names = receipt["numeric_fields"][key]
            assert names["width"] == d.values.shape[-1]
            for name in ["values", "lengths"]:
                p = folder / names[name]
                assert (
                    p.name
                    == ("format." if name == "values" else "length.") + key + ".npy"
                )
                assert p.stat().st_mode & 0o777 == 0o600
                assert (
                    receipt["files"][p.name]["sha256"]
                    == hashlib.sha256(p.read_bytes()).hexdigest()
                )
                np.testing.assert_equal(
                    np.load(p, allow_pickle=False), getattr(d, name)
                )
        total = sum(p.stat().st_size for p in folder.iterdir())
    assert not folder.exists()
    with panel.arrays(
        workspace=tmp_path, matrices=matrices, numeric_fields=keys, max_bytes=total
    ):
        pass
    with pytest.raises(ValueError, match="max_bytes"):
        with panel.arrays(
            workspace=tmp_path,
            matrices=matrices,
            numeric_fields=keys,
            max_bytes=total - 1,
        ):
            pytest.fail("published partial data")
    assert not list(tmp_path.glob("genomi-*"))


def test_empty_region_keeps_arrays_loadable(tmp_path, panel):
    with panel.arrays(
        "MT", workspace=tmp_path, matrices=[], numeric_fields=["Z"]
    ) as folder:
        assert np.load(folder / "format.Z.npy", allow_pickle=False).shape == (0, 2, 1)
        assert np.load(folder / "length.Z.npy", allow_pickle=False).shape == (0, 2)


@pytest.mark.parametrize(
    "keys",
    [[], [""], ["."], ["GT"], ["Z", "Z"], ["Z:DP"], ["../x"], ["BAD/KEY"], [None]],
)
def test_invalid_keys_leave_no_workspace(panel, tmp_path, keys):
    with pytest.raises(ValueError):
        next(panel.batches()).numeric_fields(*keys)
    with pytest.raises(ValueError):
        with panel.arrays(workspace=tmp_path, numeric_fields=keys):
            pytest.fail("accepted invalid field")
    assert not list(tmp_path.glob("genomi-*"))


@pytest.mark.parametrize(
    "token",
    [
        "1e400",
        "-1e-600",
        "inf",
        "NA",
        "3_000",
        "1,,0",
        "1,",
        "9007199254740993",
        "NaN",
        "-",
    ],
)
def test_no_silent_coercion_or_publication(tmp_path, token):
    vcf = indexed(
        tmp_path,
        "num",
        [
            "1 2 . T G . PASS . GT:X 0/1:2",
            f"1 3 . T A . PASS . GT:X 0/1:{token}",
        ],
    )
    with GenotypePanel(vcf, genome_build="GRCh38") as q:
        b = next(q.batches())
        assert b.field("X")[1, 0] == token
        with pytest.raises(ValueError, match="FORMAT/X"):
            b.numeric_fields("X")
        with pytest.raises(ValueError, match="FORMAT/X"):
            with q.arrays(workspace=tmp_path, numeric_fields=["X"], batch_size=1):
                pytest.fail("should refuse malformed numeric values")
    assert not list(tmp_path.glob("genomi-*"))


def test_minimum_numeric_size_checked_before_allocating_text_tables(
    tmp_path, panel, monkeypatch
):
    batch = next(panel.batches())

    def unexpected(*args):
        pytest.fail("allocated a text matrix for every key despite insufficient budget")

    monkeypatch.setattr(type(batch), "fields", unexpected)
    names = [f"measure_{i}" for i in range(40)]
    with pytest.raises(ValueError, match="max_bytes"):
        batch.numeric_fields(*names, max_bytes=1024)
    with pytest.raises(ValueError, match="max_bytes"):
        with panel.arrays(
            workspace=tmp_path, matrices=[], numeric_fields=names, max_bytes=1024
        ):
            pytest.fail("published oversize arrays")
    assert not list(tmp_path.glob("genomi-*"))


@pytest.mark.parametrize(
    "invalid", ["DP", "GT", b"", bytearray(), [], 3, ["GT"], ["X", "X"]]
)
def test_invalid_file_selections(tmp_path, panel, invalid):
    with pytest.raises(ValueError):
        with panel.arrays(workspace=tmp_path, matrices=[], numeric_fields=invalid):
            pytest.fail("accepted non-key input")
    assert not list(tmp_path.glob("genomi-*"))


def test_repeated_numeric_fields_preserve_missingness_across_chunks(tmp_path):
    names = tuple(f"s{i}" for i in range(193))
    cells = ["0/1:4,.,13", "./.:.", "1/0", "0|0:5,0", "0/0:-0,1.25,+3e2"]
    rows = [
        f"1 {r + 1} . C G . PASS . GT:X "
        + " ".join(cells[(j + r) % len(cells)] for j in range(len(names)))
        for r in range(100)
    ]
    vcf = indexed(tmp_path, "recurring", rows, names=names)
    with GenotypePanel(vcf, genome_build="GRCh38") as p:
        b = next(p.batches())
        got = b.numeric_fields("X")["X"]
        assert got.values.shape == (100, len(names), 3)
        expected = np.full(got.values.shape, np.nan)
        lengths = np.zeros(got.lengths.shape)
        for i, j in np.ndindex(lengths.shape):
            parts = cells[(i + j) % len(cells)].split(":")
            if len(parts) == 2:
                terms = parts[-1].split(",")
                lengths[i, j] = len(terms)
                for k, t in enumerate(terms):
                    if t != ".":
                        expected[i, j, k] = float(t)
        np.testing.assert_equal(got.values, expected)
        np.testing.assert_array_equal(np.signbit(got.values), np.signbit(expected))
        np.testing.assert_equal(got.lengths, lengths)


@pytest.mark.parametrize("token", ["?", "1e-990", "9007199254740993", "1,3,,4"])
def test_rare_invalid_values_in_repetitive_field_still_raise(tmp_path, token):
    row = "1 3 . G T . PASS . GT:X" + " 0/1:10" * 129 + " 0/1:" + token
    vcf = indexed(tmp_path, "late", [row], names=tuple(f"c{i}" for i in range(130)))
    with GenotypePanel(vcf, genome_build="GRCh38") as p:
        with pytest.raises(ValueError, match="FORMAT/X"):
            next(p.batches()).numeric_fields("X")
