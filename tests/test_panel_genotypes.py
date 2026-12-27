"""Verify genotype matrix decoding under varied FORMAT, allele and copy layouts."""

from itertools import product
from random import Random

import numpy as np
import pytest

from genomi.active_genome_index import genotype_matrix as gm
from genomi.active_genome_index import numeric_format


def record(pos, fmt, data, alt="T,G"):
    return ["1", str(pos), ".", "A", alt, ".", "PASS", ".", fmt, "\t".join(data)]


def compare(rows, names, monkeypatch):
    observed = gm.genotype_batch(rows, names)
    with monkeypatch.context() as m:
        m.setattr(gm, "_genotypes", None)
        reference = gm.genotype_batch(rows, names)
    for field in ("gt", "phase", "called", "ploidy", "phased", "biallelic"):
        np.testing.assert_array_equal(
            getattr(observed, field), getattr(reference, field), strict=True
        )
    for alt in range(4):
        np.testing.assert_array_equal(
            observed.dosage(alt), reference.dosage(alt), strict=True
        )
    for field in ("GT", "AD", "PS"):
        np.testing.assert_equal(observed.field(field), reference.field(field))
    return observed


def test_all_common_separators_missing_and_copy_order(monkeypatch):
    letters = ".012"
    cells = list(letters) + ["".join(c) for c in product(letters, "/|", letters)]
    rows = [
        record(1, "GT", cells),
        record(
            2,
            "GT:PS:AD",
            [
                gt + suffix
                for gt, suffix in zip(
                    reversed(cells),
                    ["", ":.", ":7:1,.,8", ":.:."] * (len(cells) // 4),
                    strict=True,
                )
            ],
        ),
    ]
    a = compare(rows, tuple(cells), monkeypatch)
    assert a.gt.shape == (2, len(cells), 2)
    assert a.gt.dtype == np.int32 and a.phase.dtype == np.int8
    for j, raw in enumerate(cells):
        ix = [-1 if part == "." else int(part) for part in raw[::2]]
        gt = ix if len(ix) == 2 else [*ix, -2]
        ph = [-1, -2 if len(raw) == 1 else int(raw[1] == "|")]
        for position in [(0, j), (1, len(cells) - 1 - j)]:
            assert a.gt[position].tolist() == gt
            assert a.phase[position].tolist() == ph


def test_mixed_widths_placeholders_and_complex_format(monkeypatch):
    rng = Random(537301)
    names = tuple(map(str, range(27)))
    choices = ("0/1", "1|.", "2|0", "1/2", "0", "1", ".", ".|.", "0|0")
    rows = []
    for i in range(75):
        fmt = rng.choice(["GT", "GT:AD", "GT:AD:PS"])
        m = len(fmt.split(":"))
        data = [
            rng.choice(choices) + rng.choice(["", ":5,2,0", ":.:9"][:m]) for _ in names
        ]
        rows.append(record(i + 1, fmt, data, rng.choice(["T,G", "G,<NON_REF>", "C,*"])))
    compare(rows, names, monkeypatch)
    for gt in ("|0/1", "/1", "0/1/2", "1|2|0|.", "01/02", "001", "1/02"):
        compare([record(1, "GT", [gt, "0|1"])], ("a", "b"), monkeypatch)
    single = compare([record(1, "GT", [".", "0"])], ("a", "b"), monkeypatch)
    assert single.gt.shape == (1, 2, 1)
    mixed = compare(
        [record(1, "DP", [".", "4"]), record(2, "GT", ["0|0", "0/1"])],
        ("a", "b"),
        monkeypatch,
    )
    np.testing.assert_equal(mixed.gt[0], np.full((2, 2), -2))


@pytest.mark.parametrize(
    "fmt,bad",
    [
        ("GT", "0/"),
        ("GT", "0.1"),
        ("GT", "0|4"),
        ("GT", "1|2:8"),
        ("GT", "-1"),
        ("GT", "2//1"),
        ("GT", "1|1\x00"),
        ("GT", "4/0"),
        ("GT:DP", "1::5"),
        ("GT:DP", "1/1:5:9"),
        ("GT:DP", "0/3:1"),
        ("GT:DP", ":9"),
        ("GT:DP", ""),
        ("GT:GT", "1/1:1/0"),
        ("DP:GT", "5:1/1"),
    ],
)
def test_malformed_field_and_row_specific_bounds(monkeypatch, fmt, bad):
    rows = [record(1, "GT", ["1/0", "3/1"], "C,G,T"), record(2, fmt, ["1/0", bad])]
    for decoder in (gm._genotypes, None):
        monkeypatch.setattr(gm, "_genotypes", decoder)
        with pytest.raises(ValueError):
            gm.genotype_batch(rows, ("p", "q"))


@pytest.mark.skipif(gm._genotypes is None, reason="Optional extension is not installed")
def test_buffer_shape_contract_and_projection(monkeypatch):
    parse = gm._genotypes
    assert parse(("1/2:9\t.:8",), (2,), (3,), 2) is not None
    assert parse(("0/1",), (1,), (2,), 0) is None
    assert parse(("0/1",), (1,), (2,), 2) is None
    assert parse(("0/1",), (), (2,), 1) is None
    assert parse(("0/1",), (1,), (), 1) is None
    assert parse(("0/1\t0/1",), (1,), (2,), 1) is None
    assert parse(("0/1",), (1,), (2,), 2**31 - 1) is None
    assert parse(("0|1",), (1,), (2,), 1) is not None
    rows = [record(14, "GT:AD", ["1/0:7,6", "2|1:.,0,4"])]
    limit = gm.PaddedCallLimit(1)
    with pytest.raises(ValueError, match="max_calls"):
        gm.genotype_batch(rows, ("x", "y"), limit)
    limit = gm.PaddedCallLimit(2)
    batch = gm.genotype_batch(rows, ("x", "y"), limit)
    assert limit.calls == 2
    np.testing.assert_equal(
        batch.numeric_fields("AD")["AD"].values, [[[7, 6, np.nan], [np.nan, 0, 4]]]
    )


def test_numeric_budget_diagnostic_matches_portable_reader(monkeypatch):
    batch = gm.genotype_batch([record(1, "GT:AD", ["1|0:3,7"], "C")], ("s",))
    # Two float64 components and a uint32 length need 20 bytes.
    with pytest.raises(ValueError, match="max_bytes.*batch_size") as observed:
        batch.numeric_fields("AD", max_bytes=19)
    monkeypatch.setattr(numeric_format, "_panel_fields", None)
    with pytest.raises(ValueError, match="max_bytes") as reference:
        batch.numeric_fields("AD", max_bytes=19)
    assert str(observed.value) == str(reference.value)


def test_malformed_layout_cannot_mask_earlier_allele_error(monkeypatch):
    rows = [record(1, "GT", ["0/3"]), record(2, "GT:GT", ["1/1:0/0"])]
    for decoder in (gm._genotypes, None):
        monkeypatch.setattr(gm, "_genotypes", decoder)
        with pytest.raises(ValueError, match="allele index exceeds"):
            gm.genotype_batch(rows, ("sample",))
