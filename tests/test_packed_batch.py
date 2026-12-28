"""Exercise both public paths, including projected, unmodified FORMAT values."""

import tracemalloc

import numpy as np
import pysam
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


def read_one_batch(stream):
    if tracemalloc.is_tracing():
        pytest.skip("Requires an isolated allocation trace")
    tracemalloc.start()
    try:
        saved = next(stream)
        held, peak = tracemalloc.get_traced_memory()
        return saved, held, peak
    finally:
        tracemalloc.stop()
        stream.close()


@pytest.mark.parametrize("live, subset", [(False, True), (True, True), (False, False)])
def test_buffer_and_release_format_text(tmp_path, live, subset):
    """Discard skipped columns promptly and release buffered rows before yielding."""
    h = header()
    h.formats.add("X", 1, "String", "X")
    record = site(h)
    count, size = 64, 1 << 17
    record.samples["s1"]["X"] = "kept"
    record.samples["s2"]["X"] = "a" * size
    path = tmp_path / "wide.vcf.gz"
    with pysam.VariantFile(str(path), "wz", header=h) as out:
        for _ in range(count):
            out.write(record)
    pysam.tabix_index(str(path), preset="vcf")

    options = {"samples": ["s1"] if subset else None, "genome_build": "38"}
    with (
        GenotypePanel(path, **options) as panel,
        pysam.VariantFile(str(path)) as handle,
    ):
        stream = (
            GenotypePanel.decode(handle, packed=True, **options)
            if live
            else panel.batches(packed=True)
        )
        saved, held, peak = read_one_batch(stream)
    assert held < count * size // 2
    if subset:
        assert peak < count * size // 2
    expected = ["kept"] if subset else ["kept", "a" * size]
    assert saved.unpack().field("X").tolist() == [expected] * count


def test_narrow_gt_selection_in_wide_panel(tmp_path):
    width, count = 4097, 512
    names = tuple(f"s{i}" for i in range(width))
    row = "1 42 . A C . PASS . GT " + "0|0 " * (width - 1) + "1|0"
    source = indexed(tmp_path, "wide_gt", [row] * count, names=names)
    with GenotypePanel(source, samples=[names[-1]], genome_build="38") as panel:
        saved, _, peak = read_one_batch(panel.batches(packed=True))
    assert peak < count * width * 4 // 2
    assert saved.calls.nbytes == count
    assert saved.unpack().field("GT").tolist() == [["1|0"]] * count


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("alt,gt", [("C,<NON_REF>", "1/2"), ("C", "0|1")])
def test_packed_sites_survive_edits_to_expanded_batches(tmp_path, direct, alt, gt):
    source = indexed(
        tmp_path, "snapshot", [f"1 2 rs5 A {alt} 15 PASS . GT {gt}"], names=("a",)
    )
    with GenotypePanel(source, genome_build="38") as panel:
        (base,) = panel.batches("1")
        if direct:
            (saved,) = panel.batches("1", packed=True)
        else:
            saved = base.pack()
    expected = base.dosage()
    for changed in (base, saved.unpack()):
        for field in ("pos", "ids", "ref", "alt", "qual", "filters", "info", "formats"):
            value = getattr(changed, field)
            assert not np.shares_memory(getattr(saved, field), value)
            value[0] = 9 if field == "pos" else "C,T"
        fresh = saved.unpack()
        assert (fresh.pos[0], fresh.alt[0]) == (2, alt)
        assert fresh.ids[0] == "rs5"
        assert fresh.formats[0] == "GT"
        np.testing.assert_equal(fresh.dosage(), expected)
        assert fresh.biallelic.tolist() == [alt == "C"]
