"""Differential and boundary checks for the optional GT bit decoder."""

import sys

import numpy as np
import pytest

native = pytest.importorskip("genomi.active_genome_index._panel_fields")
decode = native.diploid_bits


@pytest.mark.parametrize("sep", ["|", "/"])
def test_row_padding_copy_order_and_selection(sep):
    rng = np.random.default_rng(53)
    for width in (*range(1, 18), 31, 32, 33, 255, 256, 257, 4097):
        calls = rng.integers(0, 2, size=(9, width, 2), dtype=np.uint8)
        rows = tuple("\t".join(f"{a}{sep}{b}" for a, b in row) for row in calls)
        order = tuple(rng.permutation(width).tolist())
        for columns in (None, order, order[::3], (width - 1,)):
            gt = calls if columns is None else calls[:, columns]
            expected = np.packbits(gt.reshape(len(rows), -1), axis=1)
            payload, phased = decode(rows, width, columns)
            assert type(payload) is bytes
            assert payload == expected.tobytes()
            assert phased is (sep == "|")


def test_only_selected_cells_determine_phase_and_alleles():
    rows = (".|.\t1/0\t2|1\t0/1", "1/1\t0/0\t./.\t1/1")
    assert decode(rows, 4, (3, 1)) == (b"\x60\xc0", False)
    assert decode(rows, 4, None) is None
    assert decode(("0|1\t1/0",), 2, (0,)) == (b"\x40", True)
    assert decode(("0|1\t1/0",), 2, (1,)) == (b"\x80", False)


@pytest.mark.parametrize(
    "cell",
    [
        "",
        ".",
        "./.",
        "0|.",
        ".|1",
        "9|0",
        "1|2",
        "0",
        "1|1|1",
        "|0|1",
        "01|1",
        "1|0:5",
        "0/1",
        "0?1",
        "0\x001",
        "0|é",
        "１|0",
    ],
)
def test_unsupported_or_mixed_selected_calls_defer_entire_batch(cell):
    rows = ("0|1\t1|0", f"1|1\t{cell}")
    assert decode(rows, 2, None) is None
    assert decode(rows, 2, (1,)) is None


def test_all_ascii_substitutions_in_full_bytes_tail_and_skipped_cells():
    row = "\t".join(["1|0", "0|1", "1|1", "0|0"] * 2 + ["1|0", "0|1"])
    selected = (9, 0, 7, 4, 2)
    for i in range(len(row)):
        # Only an unselected GT can use other alleles or a different phase.
        valid = ("01", "|", "01", "\t")[i % 4]
        skipped = (".0123456789", "|/", ".0123456789", "\t")[i % 4]
        for ch in map(chr, range(128)):
            changed = row[:i] + ch + row[i + 1 :]
            rows = (row, changed)
            assert (decode(rows, 10, None) is not None) == (ch in valid)
            allowed = valid if i // 4 in selected else skipped
            assert (decode(rows, 10, selected) is not None) == (ch in allowed)
    assert decode((row + "\t",), 10, (2,)) is None
    assert decode((row[:-1],), 10, (2,)) is None


def test_shapes_and_integer_bounds_are_checked_before_allocating():
    class Rows(tuple):
        pass

    row = ("1|0",)
    for width in (-sys.maxsize - 1, -1, 0, 2, 2**31 - 1, sys.maxsize // 4, sys.maxsize):
        assert decode(row, width, None) is None
        assert decode(row, width, (0,)) is None
    for lines in ((), Rows(row), list(row), (b"1|0",), (*row, None)):
        assert decode(lines, 1, None) is None
    for columns in ((), (-1,), (1,), (sys.maxsize,), (0.0,), (True,), [0]):
        assert decode(row, 1, columns) is None
    with pytest.raises(OverflowError):
        decode(row, sys.maxsize + 1, None)
    with pytest.raises(OverflowError):
        decode(row, 1, (sys.maxsize + 1,))
