"""Compare selected numeric fields with independent readings and the portable decoder."""

from contextlib import ExitStack
from random import Random

import numpy as np
import pytest

from genomi import GenotypePanel
from genomi.active_genome_index import numeric_format as numeric
from tests.test_callsets import indexed


def read(path, other):
    with ExitStack() as stack:
        primary, control = (
            stack.enter_context(GenotypePanel(p, genome_build="GRCh38"))
            for p in (path, other)
        )
        for block in GenotypePanel.align(
            {"a": primary, "b": control}, 1, join="outer", batch_size=13
        ):
            source = block["a"]
            assert block.shared_samples == ("B", "C")
            result = source.numeric_fields("Q", "Y", "omitted", shared=True)
            for name, raw in source.fields("Q", "Y", "omitted", shared=True).items():
                array = result[name]
                width = max(
                    (len(v.split(",")) for v in raw.flat if v is not None), default=1
                )
                expected = np.full((*raw.shape, width), np.nan)
                sizes = np.zeros(raw.shape, "<u4")
                for pos, token in np.ndenumerate(raw):
                    if token is not None:
                        values = token.split(",")
                        sizes[pos] = len(values)
                        for j, part in enumerate(values):
                            if part != ".":
                                expected[(*pos, j)] = float(part)
                np.testing.assert_array_equal(array.lengths, sizes, strict=True)
                np.testing.assert_array_equal(array.values, expected, strict=True)
                np.testing.assert_array_equal(
                    np.signbit(array.values), np.signbit(expected)
                )
                yield array.values.tobytes(), array.lengths.tobytes()


def test_numeric_projections_match_portable_and_text_readers(tmp_path, monkeypatch):
    rng = Random(29021)
    tokens = [
        "0",
        "-0",
        "+.19",
        "33.",
        "+1e-8",
        "-211E+0",
        "1e-310",
        "1.23e+280",
        "0.003124557810197",
        "2.2250738585072014e-308",
        "7,.,-0",
        ".",
        ".,.,1,3",
    ]
    rows = []
    for i in range(1, 181):
        if i % 7 == 0:
            continue
        fmt = rng.choice(("GT:Q:Y", "Y:Q", "Q:GTX:Y", "GT:Y", "Q", "GT", "GT:Z"))
        samples = []
        for sample in ("B", "unshared", "C"):
            keys = fmt.split(":")
            cells = [
                (
                    "1|0"
                    if k == "GT"
                    else "invalid"
                    if sample == "unshared"
                    else rng.choice(tokens)
                )
                for k in keys
            ]
            samples.append(":".join(cells[: rng.randint(1, len(keys))]))
        row = f"1 {i} . A T . PASS . {fmt} " + " ".join(samples)
        rows.append(row)
        if i % 17 == 0:
            rows.append(row)
    path = indexed(tmp_path, "a", rows, names=("B", "unshared", "C"))
    other = indexed(
        tmp_path,
        "b",
        [f"1 {i} . A T . PASS . GT 0/0 1/0 0/1" for i in range(1, 181)],
        names=("D", "C", "B"),
    )
    first = list(read(path, other))
    monkeypatch.setattr(numeric, "_panel_fields", None)
    assert first and first == list(read(path, other))


@pytest.mark.parametrize(
    "value",
    [
        "1_0",
        "1e",
        "1e309",
        "1e-324",
        "1.E+4e3",
        "1e-500,2",
        "--3",
        "9007199254740993",
        "0x1p3",
        "+.",
        "1,,2",
        "0,",
        "NaN",
        "-Inf",
    ],
)
def test_malformed_or_inexact_input_reaches_the_same_error(
    tmp_path, monkeypatch, value
):
    path = indexed(tmp_path, "err", [f"1 1 . A C . PASS . Z:Q {value}:1.0"])
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        x = next(panel.batches())
        with pytest.raises(ValueError) as error:
            x.numeric_fields("Q", "Z")
        monkeypatch.setattr(numeric, "_panel_fields", None)
        with pytest.raises(ValueError) as second:
            x.numeric_fields("Q", "Z")
        assert str(error.value) == str(second.value)


def test_long_exact_numbers_and_large_key_lists(tmp_path):
    file = indexed(
        tmp_path,
        "large",
        [
            "1 1 . G T . . . GT:A:B 1/0:9007199254740992:0.00000000000000000000000000000000000000000000000000000000000000001"
        ],
    )
    with GenotypePanel(file, genome_build="GRCh38") as panel:
        batch = next(panel.batches())
        for extra in (0, 253, 254):
            fields = batch.numeric_fields(
                "A", "B", *(f"X{i}" for i in range(extra)), max_bytes=2**80
            )
            assert fields["A"].values.item() == 2**53
            assert fields["B"].values.item() == float(batch.field("B").item())
            assert sum(x.lengths.item() for x in fields.values()) == 2


def test_raw_gt_does_not_accept_extra_trailing_values(tmp_path):
    file = indexed(tmp_path, "extra", ["1 1 . G T . . . GT:A:B 1/0:4:2:."])
    with (
        GenotypePanel(file, genome_build="GRCh38") as panel,
        pytest.raises(ValueError, match="more values"),
    ):
        next(panel.batches())
