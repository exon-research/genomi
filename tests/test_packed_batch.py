"""Exercise both public paths, including projected, unmodified FORMAT values."""

import numpy as np
import pytest

from genomi import GenotypePanel
from genomi.active_genome_index import packed_batch as compact
from tests.test_callsets import indexed
from tests.test_panel_stream import header, site


def same(expected, packed):
    expanded = packed.unpack()
    assert expanded.samples == packed.samples == expected.samples
    assert expanded.chrom == packed.chrom == expected.chrom
    for name in ("pos", "ids", "ref", "alt", "qual", "filters", "info", "formats"):
        np.testing.assert_equal(getattr(packed, name), getattr(expected, name))
        np.testing.assert_equal(getattr(expanded, name), getattr(expected, name))
    for name in ("gt", "phase", "phased", "ploidy", "called", "biallelic"):
        np.testing.assert_equal(getattr(expanded, name), getattr(expected, name))
    np.testing.assert_equal(expanded.dosage(), expected.dosage())
    for key in ("GT", "DP", "X", "PS"):
        np.testing.assert_equal(expanded.field(key), expected.field(key))
    rows = [len(expected.pos) - 1, 0, 0]
    gt, phase = packed.calls.unpack(rows)
    np.testing.assert_equal(gt, expected.gt[rows])
    np.testing.assert_equal(phase, expected.phase[rows])


@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("samples", [None, ["c", "a"], ["b"]])
@pytest.mark.parametrize("size", [1, 2, 10])
def test_pack_and_read(tmp_path, monkeypatch, portable, samples, size):
    if portable:
        monkeypatch.setattr(compact, "_diploid_bits", None)
    source = indexed(
        tmp_path,
        "sample",
        [
            "1 10 a A C 30 PASS AC=2 GT 0|1 1|0 1|1",
            "1 10 b T C 90 PASS AC=1 GT 1|0 0|0 0|1",
            "1 11 c C A 40 PASS . GT 1/0 0/0 0/1",
            "1 12 d G A,T 30 PASS . GT 1|2 0|0 0|1",
            "1 13 e T A 30 PASS . GT 0|. ./0 .",
            "1 14 f G T 20 q20 . GT:PS:X 0|1:1:αβ 1/0:. 0|1:2:ab",
            "1 15 g C T 60 PASS . GT 1 0/0 1/0/0",
            "1 16 h T A 70 PASS . GT |0|1 00/1 1|1",
            "1 17 i C . 30 PASS . X 11 22 33",
        ],
        names=("a", "b", "c"),
    )
    with GenotypePanel(source, genome_build="GRCh38", samples=samples) as panel:
        expected = list(panel.batches(batch_size=size))
        result = list(panel.batches(packed=True, batch_size=size))
        (single,) = panel.batches("1", positions=[10], packed=True)
        assert single.calls.nbytes == 2
        assert single.calls.bits.shape == (2, 1)
        assert single._text is None
    for batch, saved in zip(expected, result, strict=True):
        same(batch, saved)
        same(batch, batch.pack())


def test_stream_with_edits_and_extra_format():
    h = header()
    rows = [site(h), site(h, pos=105), site(h, contig="chr2")]
    rows[0].samples[0]["DP"] = 181
    options = {"genome_build": "38", "samples": ["s2", "s1"]}
    expected = GenotypePanel.decode(rows, **options)
    saved = list(GenotypePanel.decode(iter(rows), packed=True, **options))
    assert len(saved) == 2
    for regular, batch in zip(expected, saved, strict=True):
        same(regular, batch)


@pytest.mark.parametrize("alt,bad", [(".", "0|1"), ("C", "0|2"), ("C", "0!1")])
def test_validate_only_selected_gt(tmp_path, alt, bad):
    source = indexed(
        tmp_path,
        "calls",
        [
            f"1 2 a A {alt} 10 PASS . GT {bad} 0|0",
        ],
        names=("a", "b"),
    )
    with GenotypePanel(source, genome_build="38") as panel:
        with pytest.raises(ValueError, match="GT"):
            list(panel.batches(packed=True))
    with GenotypePanel(source, genome_build="38", samples=["b"]) as panel:
        (batch,) = panel.batches(packed=True)
        np.testing.assert_equal(batch.unpack().gt, [[[0, 0]]])
        with pytest.raises(ValueError, match="boolean"):
            list(panel.batches(packed=1))
    with pytest.raises(ValueError, match="boolean"):
        GenotypePanel.decode([], genome_build="38", packed=1)
