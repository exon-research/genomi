"""Resolve individual GT copies without changing the call or phase masks."""

from dataclasses import replace

import numpy as np
import pysam
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


def test_indexed_alleles_preserve_record_sample_and_copy_order(tmp_path):
    path = indexed(
        tmp_path,
        "copies",
        [
            "chr1 10 a aC a,AcT . q10 . GT:FT 1/2:q10 1/1:PASS 2|0:PASS",
            "chr1 10 b G <DEL:Me>,*,G]chrX:30] . PASS . GT |2/3|1 0/1 ./2",
            "chr1 11 c C . . PASS . GT 0/. 0/0 0",
            "chr1 12 d T A . PASS . DP 9 8 7",
            "chrM 13 e T A . PASS . GT . 0 1",
        ],
        names=("A", "B", "C"),
        csi=True,
    )
    with GenotypePanel(path, genome_build="GRCh38", samples=["C", "A"]) as panel:
        batch, haploid = panel.batches()

    copies = batch.alleles()
    assert copies.dtype == object
    assert copies.shape == batch.gt.shape == (4, 2, 3)
    assert copies.tolist() == [
        [["AcT", "aC", None], ["a", "AcT", None]],
        [[None, "*", None], ["*", "G]chrX:30]", "<DEL:Me>"]],
        [["C", None, None], ["C", None, None]],
        [[None, None, None], [None, None, None]],
    ]
    assert batch.gt[2].tolist() == [[0, -2, -2], [0, -1, -2]]
    assert batch.ploidy.tolist() == [[2, 2], [2, 3], [1, 2], [0, 0]]
    assert copies[batch.called & batch.phased].tolist() == [["AcT", "aC", None]]
    assert batch.field("GT")[1].tolist() == ["./2", "|2/3|1"]
    assert haploid.alleles().tolist() == [[["A"], [None]]]


def test_placeholders_keep_their_slots_and_resolved_siblings(tmp_path):
    path = indexed(
        tmp_path,
        "blocks",
        [
            "1 1 . C <NON_REF>,G . PASS . GT 1|2 2|0",
            "1 2 . A *,<*> . PASS . GT 1/2 2/0",
            "1 3 . T <non_ref> . PASS . GT 0/1 0/0",
        ],
        names=("A", "B"),
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        (batch,) = panel.batches()
    copies = batch.alleles()
    assert copies.tolist() == [
        [[None, "G"], ["G", "C"]],
        [["*", None], [None, "A"]],
        [["T", None], ["T", "T"]],
    ]
    assert batch.called.tolist() == [[False, True], [False, False], [False, True]]
    np.testing.assert_equal(batch.dosage(2)[0], [np.nan, 1])
    copies[0, 0, 1] = "changed"
    assert batch.alleles()[0, 0, 1] == "G"
    assert batch.gt[0, 0].tolist() == [1, 2]


def test_live_records_resolve_large_local_indices_after_selection():
    header = pysam.VariantHeader()
    header.contigs.add("1", length=200)
    header.formats.add("GT", 1, "String", "Genotype")
    for name in ("A", "B"):
        header.add_sample(name)
    alts = [f"<allele{i}>" for i in range(1, 257)]
    wide = header.new_record(contig="1", start=19, stop=20, alleles=("T", *alts))
    wide.samples["A"]["GT"] = (256, None, 1, 0)
    wide.samples["B"]["GT"] = (10,)
    narrow = header.new_record(contig="1", start=9, alleles=("C", "A"))
    narrow.samples["A"]["GT"] = (0, 1)
    narrow.samples["B"]["GT"] = (1, 0)
    records = [wide, narrow]
    (batch,) = GenotypePanel.decode(records, genome_build="GRCh38", samples=["B", "A"])
    assert batch.pos.tolist() == [20, 10]
    copies = batch.alleles()
    for row, record in enumerate(records):
        for col, name in enumerate(("B", "A")):
            expected = record.samples[name].alleles
            padding = [None] * (4 - len(expected))
            assert copies[row, col].tolist() == [*expected, *padding]


@pytest.mark.parametrize("invalid", [-3, 2])
def test_invalid_indices_cannot_wrap_to_an_allele_or_a_missing_slot(tmp_path, invalid):
    path = indexed(tmp_path, "valid", ["1 1 . G A . PASS . GT 0/1"])
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        (batch,) = panel.batches()
    gt = batch.gt.copy()
    gt[0, 0, 1] = invalid
    with pytest.raises(ValueError, match="allele index"):
        replace(batch, gt=gt).alleles()
