"""Lossless storage and selective decoding of synthetic genotype batches."""

import numpy as np
import pytest

from genomi.active_genome_index.genotype_matrix import genotype_batch
from genomi.active_genome_index.packed_calls import PackedCalls


def check_calls(packed, gt, phase):
    assert packed.shape == gt.shape
    for rows in (None, [2, 0, 2], np.array([1], np.uint64), []):
        ix = slice(None) if rows is None else rows
        alleles, separators = packed.unpack(rows)
        np.testing.assert_array_equal(alleles, gt[ix], strict=True)
        np.testing.assert_array_equal(separators, phase[ix], strict=True)
        alleles.fill(9)
        separators.fill(0)
    np.testing.assert_array_equal(packed.unpack()[0], gt, strict=True)
    np.testing.assert_array_equal(packed.unpack()[1], phase, strict=True)


@pytest.mark.parametrize("samples", [1, 2, 3, 4, 5, 7, 8, 129])
@pytest.mark.parametrize("phased", [False, True])
def test_diploid_copy_order_tail_bits_and_snapshot(samples, phased):
    gt = np.random.default_rng(49).integers(2, size=(3, samples, 2), dtype=np.int32)
    phase = np.empty(gt.shape, dtype=np.int8)
    phase[:] = (-1, phased)
    bits = np.packbits(gt.reshape(3, -1), axis=1, bitorder="big")
    direct = PackedCalls.from_diploid(bits, samples, phased)
    inferred = PackedCalls.from_arrays(gt, phase)
    expected = gt.copy(), phase.copy()
    expected_bits = bits.copy()
    gt.fill(0)
    phase.fill(0)
    bits.fill(0)
    for packed in (direct, inferred):
        assert packed.nbytes == 3 * ((samples + 3) // 4)
        assert packed.uniform_phased is bool(phased)
        view = packed.bits
        np.testing.assert_array_equal(view, expected_bits, strict=True)
        assert np.shares_memory(view, packed.bits)
        with pytest.raises(ValueError):
            view.setflags(write=True)
        with pytest.raises(ValueError):
            view[0, 0] = 0
        check_calls(packed, *expected)


@pytest.mark.parametrize("tokens", [
    ("1", ".", "/2", "|0"),
    ("1|0", "0/1", "1/1", "0|0"),
    ("|1|0", "|0|0", "/1|0", "1|1"),
    ("0", "|1/0/.|2", ".", "/2|1"),
])
def test_batch_separators_ploidy_missing_and_padding(tokens):
    def record(i, fmt, cells):
        return ["1", str(i), ".", "A", "T,G", ".", "PASS", ".", fmt, "\t".join(cells)]

    rows = [
        record(1, "GT", tokens),
        record(2, "GT", reversed(tokens)),
        record(3, "GT", tokens),
    ]
    batch = genotype_batch(rows, ("Z", "Y", "B", "A"))
    gt, phase = batch.gt[:, ::-1], batch.phase[:, ::-1]
    packed = PackedCalls.from_arrays(gt, phase)
    assert packed.bits is None
    assert packed.nbytes == gt.size
    expected = gt.copy(), phase.copy()
    gt.fill(0)
    phase.fill(0)
    check_calls(packed, *expected)


@pytest.mark.parametrize("maximum,width", [
    (61, 1), (62, 2), (127, 2), (16381, 2), (16382, 4),
    (2**30 - 3, 4), (2**30 - 2, 5), (2**31 - 1, 5),
])
def test_allele_range_and_sentinel_values(maximum, width):
    gt = np.array([[[maximum, -1]], [[-1, -2]], [[-2, -2]]], np.int32)
    phase = np.array([[[0, 1]], [[-1, -2]], [[-2, -2]]], np.int8)
    packed = PackedCalls.from_arrays(gt.astype(np.int64), phase.astype(np.int16))
    assert packed.uniform_phased is None
    assert packed.nbytes == gt.size * width
    check_calls(packed, gt, phase)


@pytest.mark.parametrize("copies", [1, 2, 3])
def test_empty_batch(copies):
    shape = (0, 5, copies)
    packed = PackedCalls.from_arrays(np.empty(shape, np.int32), np.empty(shape, np.int8))
    assert packed.nbytes == 0
    assert [a.shape for a in packed.unpack()] == [shape, shape]


@pytest.mark.parametrize("gt,phase", [
    ([[0]], [[-1]]),
    ([[[0, 1]]], [[[-1]]]),
    ([[[0.5]]], [[[-1]]]),
    ([[[0]]], [[[0.5]]]),
    ([[[-3]]], [[[-1]]]),
    ([[[2**31]]], [[[-1]]]),
    ([[[0]]], [[[255]]]),
    (np.ma.array([[[0]]], mask=True), [[[-1]]]),
    ([[[0]]], [[[-2]]]),
    ([[[-2]]], [[[-1]]]),
    ([[[-2, 1]]], [[[-2, 0]]]),
    ([[[1, 0]]], [[[-1, -1]]]),
])
def test_invalid_call_arrays(gt, phase):
    with pytest.raises(ValueError):
        PackedCalls.from_arrays(np.asanyarray(gt), np.asanyarray(phase))


@pytest.mark.parametrize("bits,samples,phased", [
    (np.zeros(1, np.uint8), 1, True),
    (np.zeros((1, 1), np.int8), 1, True),
    (np.ma.array([[0]], dtype=np.uint8, mask=True), 1, True),
    (np.zeros((1, 1), np.uint8), 5, True),
    (np.ones((1, 1), np.uint8), 3, True),
    (np.zeros((1, 0), np.uint8), 0, True),
    (np.zeros((1, 1), np.uint8), True, True),
    (np.zeros((1, 1), np.uint8), 3.0, True),
    (np.zeros((1, 1), np.uint8), 3, 1),
])
def test_invalid_diploid_payload(bits, samples, phased):
    with pytest.raises(ValueError):
        PackedCalls.from_diploid(bits, samples, phased)


def test_checked_record_indices():
    packed = PackedCalls.from_diploid(np.array([[128], [64]], np.uint8), 1, False)
    calls, _ = packed.unpack([np.uint64(1), 0])
    np.testing.assert_array_equal(calls, [[[0, 1]], [[1, 0]]])
    for rows in (0, [[1]], [0.5], [True], [0, False], np.ma.array([1], mask=True)):
        with pytest.raises(ValueError):
            packed.unpack(rows)
    for rows in ([-1], [2], [2**64], np.array([2**64 - 1], dtype=np.uint64)):
        with pytest.raises(IndexError):
            packed.unpack(rows)
