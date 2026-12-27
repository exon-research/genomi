"""Column selection must preserve every allele, phase separator and FORMAT value."""

import numpy as np
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


@pytest.mark.parametrize("batch_size", [1, 3, 12])
@pytest.mark.parametrize("columns", [(2, 1, 0), (0, 2), (1,)])
def test_genotype_projection_independent_of_adjacent_calls(
    tmp_path, batch_size, columns
):
    samples = ("a", "b", "γ")
    rows = [
        ("GT", ("0|1", "./1", "1/1")),
        # Same total length as three diploid calls, different field boundaries.
        ("GT", ("1", "0|0", "1/0/0")),
        ("GT", ("0|1|0", ".|.", ".")),
        ("GT:X", ("1/0:ab", "0|0:12", "0/.:..")),
        ("GT:X", ("1|0:αβ", "1/0:cu", "0/1:xy")),
        ("GT:X", ("1/1", "./.:a", "0/1:abc")),
        ("X", ("011", "abc", "999")),
        ("GT", ("|0|1", "/0|0", "|1/0")),
        ("GT", ("0", "1", ".")),
    ]
    source = indexed(
        tmp_path,
        "variable",
        [
            f"1 {i} v{i} A C 44 PASS AC=1 {fmt} {' '.join(values)}"
            for i, (fmt, values) in enumerate(rows, 1)
        ],
        names=samples,
    )
    selection = [samples[i] for i in columns]
    with GenotypePanel(source, genome_build="GRCh38", samples=selection) as panel:
        observed = []
        for b in panel.batches(batch_size=batch_size):
            assert b.samples == tuple(selection)
            assert b.ploidy.dtype == np.intp
            assert b.dosage().dtype == np.float64
            for row, pos in enumerate(b.pos):
                fmt, raw = rows[pos - 1]
                observed.append(pos)
                for j, src in enumerate(columns):
                    fields = dict(zip(fmt.split(":"), raw[src].split(":")))
                    gt = fields.get("GT")
                    assert b.field("GT")[row, j] == gt
                    assert b.field("X")[row, j] == fields.get("X")
                    copies = [
                        -1 if c == "." else int(c) for c in gt or "" if c not in "|/"
                    ]
                    assert b.ploidy[row, j] == len(copies)
                    assert b.gt[row, j, : len(copies)].tolist() == copies
                    assert np.all(b.gt[row, j, len(copies) :] == -2)
                    assert b.phased[row, j] == (len(copies) > 1 and "/" not in gt)
                    called = bool(copies) and -1 not in copies
                    assert b.called[row, j] == called
                    for allele in (0, 1, 2):
                        actual = b.dosage(allele)[row, j]
                        if called and allele < 2:
                            assert actual == copies.count(allele)
                        else:
                            assert np.isnan(actual)
        assert observed == list(range(1, len(rows) + 1))


def test_reorder_does_not_hide_an_invalid_selected_call(tmp_path):
    source = indexed(
        tmp_path,
        "bad",
        ["2 16 . A C . PASS . GT 0|0 1|2 1|0"],
        names=("a", "b", "c"),
    )
    with GenotypePanel(source, genome_build="GRCh38", samples=["c", "a"]) as panel:
        assert next(panel.batches()).field("GT").tolist() == [["1|0", "0|0"]]
    with GenotypePanel(source, genome_build="GRCh38", samples=["c", "b"]) as panel:
        with pytest.raises(ValueError, match="allele index"):
            next(panel.batches())


def test_recurrent_genotypes_keep_individual_format_values_and_phase(tmp_path):
    names = tuple(f"s{i}" for i in range(60))
    tokens = ["1|0", "0/0", "0|0", "1|0|1", ".|0", "0", "0/1|.", "1|0"]
    fields = [
        f"{tokens[i % len(tokens)]}:{50 + i}:{'PASS' if i % 2 else 'q10'}"
        for i in range(len(names))
    ]
    path = indexed(
        tmp_path,
        "repeated",
        ["1 43 . A G . PASS . GT:DP:FT " + " ".join(fields)],
        names=names,
    )
    with GenotypePanel(path, genome_build="GRCh38", samples=names[::-1]) as f:
        block = next(f.batches())
        assert block.field("DP").tolist() == [
            [str(i + 50) for i in reversed(range(len(names)))]
        ]
        assert block.field("FT").tolist() == [[s.split(":")[2] for s in fields[::-1]]]
        np.testing.assert_array_equal(
            block.phase[0, -8:][::-1],
            [
                [-1, 1, -2],
                [-1, 0, -2],
                [-1, 1, -2],
                [-1, 1, 1],
                [-1, 1, -2],
                [-1, -2, -2],
                [-1, 0, 1],
                [-1, 1, -2],
            ],
        )
        np.testing.assert_allclose(
            block.dosage()[0, -8:][::-1], [1, 0, 0, 2, np.nan, 0, np.nan, 1]
        )


@pytest.mark.parametrize(
    "fmt,sample", [("GT:FT", "0/1:PASS:14"), ("DP", "8:9"), (".", "0/1")]
)
def test_column_validation_even_when_genotype_is_repeated_or_absent(
    tmp_path, fmt, sample
):
    path = indexed(
        tmp_path,
        "invalid",
        [f"1 5 . C G . PASS . {fmt} {sample} {sample}"],
        names=("a", "b"),
    )
    with GenotypePanel(path, genome_build="GRCh38", samples=["b", "a"]) as panel:
        with pytest.raises(ValueError, match="FORMAT"):
            next(panel.batches())


def test_multiallelic_index_is_local_to_each_record(tmp_path):
    # Two identical GTs can be valid at one site and invalid at another.
    path = indexed(
        tmp_path,
        "local-alleles",
        [
            "1 1 . A G,C . PASS . GT:DP 0|2:19",
            "1 2 . C G . PASS . GT:DP 0|2:19",
        ],
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        assert next(panel.batches(1, 1, 1)).dosage(2).tolist() == [[1]]
        with pytest.raises(ValueError, match="allele index"):
            next(panel.batches())


def test_one_record_can_be_missing_gt_next_to_a_haploid_dot(tmp_path):
    source = indexed(
        tmp_path,
        "absence",
        [
            "1 13 . A C . PASS . GT:FT .:q20",
            "1 14 . G C . PASS . FT q30",
            "1 15 . G C . PASS . GT:FT 0:q30",
        ],
    )
    with GenotypePanel(source, genome_build="GRCh38") as f:
        b = next(f.batches())
        assert b.gt[:, 0, :].tolist() == [[-1], [-2], [0]]
        assert b.phase[:, 0, :].tolist() == [[-1], [-2], [-1]]
        assert b.ploidy[:, 0].tolist() == [1, 0, 1]
        assert b.called[:, 0].tolist() == [False, False, True]
        assert b.field("GT")[:, 0].tolist() == [".", None, "0"]
