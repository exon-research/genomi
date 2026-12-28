"""Full scans and indexed selections must return the same evidence."""

import numpy as np
import pytest

from genomi import GenotypePanel
from genomi.active_genome_index import indexed_vcf, panel_records
from tests.test_callsets import indexed


@pytest.mark.parametrize("csi", [False, True])
def test_whole_contig_cursor_and_nested_selection(tmp_path, monkeypatch, csi):
    monkeypatch.setattr(indexed_vcf, "_STREAM_THRESHOLD", 0)
    path = indexed(
        tmp_path,
        "dense",
        [
            "1 0 tel A C . PASS . GT 1|0 0|0",
            "1 1 x C T . PASS . GT:X 1|0:α 0|0:a",
            "1 1 y C A . PASS . GT:X 1|1:τ 1|0:b",
            "1 3 z C T . PASS . GT:X 0|1:γ 1|1:c",
        ],
        names=("a", "b"),
        csi=csi,
    )
    with GenotypePanel(path, genome_build="38", samples=["b", "a"]) as panel:
        stream = panel.batches("chr1", batch_size=1, packed=True)
        head = next(stream)
        (direct,) = panel.batches("1", 1, 3)
        all_rows = [head, *stream]
        np.testing.assert_array_equal(direct.ids, ["x", "y", "z"])
        np.testing.assert_array_equal(
            direct.field("X"), np.concatenate([r.unpack().field("X") for r in all_rows])
        )
        np.testing.assert_array_equal(
            direct.gt, np.concatenate([r.calls.unpack()[0] for r in all_rows])
        )
        partial = panel.batches(batch_size=1)
        assert next(partial).ids[0] == "x"
        partial.close()
        assert next(panel.batches("1", 3, 3)).ids[0] == "z"


def test_multiple_contigs_stay_separate(tmp_path, monkeypatch):
    monkeypatch.setattr(indexed_vcf, "_STREAM_THRESHOLD", 0)
    path = indexed(
        tmp_path,
        "sorted",
        [
            "1 12 x C T . PASS . GT 1|0",
            "2 31 y C A . PASS . GT 1|1",
        ],
    )
    with GenotypePanel(path, genome_build="38") as panel:
        assert [b.chrom for b in panel.batches()] == ["1", "2"]


def test_whole_contig_validates_width_and_detects_mutation(tmp_path, monkeypatch):
    monkeypatch.setattr(indexed_vcf, "_STREAM_THRESHOLD", 0)
    bad = indexed(tmp_path, "missing", ["1 2 x C T . PASS . GT 1|0 0|0"])
    with GenotypePanel(bad, genome_build="38") as panel:
        with pytest.raises(ValueError, match="sample count"):
            list(panel.batches(packed=True))
    path = indexed(
        tmp_path,
        "stable",
        [
            "1 2 x C T . PASS . GT 1|0",
            "1 3 y A T . PASS . GT 0|0",
        ],
    )
    with GenotypePanel(path, genome_build="38") as panel:
        it = panel.batches(batch_size=1)
        next(it)
        with path.open("ab") as out:
            out.write(b"\n")
        with pytest.raises(ValueError, match="changed"):
            next(it)


def test_separator_count(tmp_path, monkeypatch):
    for native in (True, False):
        if not native:
            monkeypatch.setattr(panel_records, "_tab_count", None)
        for size in (1, 2, 15, 16, 17, 32, 64, 4097):
            for value in ("0|0", "", "1/2:x", "0/1:τ"):
                assert panel_records._width("\t".join([value] * size)) == size
