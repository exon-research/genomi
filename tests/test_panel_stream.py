"""A caller may filter, change and reorder records before decoding genotypes."""

import numpy as np
import pysam
import pytest

from genomi import GenotypePanel
from genomi._python_api import python_matches


def header():
    h = pysam.VariantHeader()
    h.add_line("##reference=GRCh38")
    for name in ("chr1", "chr2"):
        h.contigs.add(name, length=1000)
    for name in ("s1", "s2"):
        h.add_sample(name)
    h.filters.add("q20", None, None, "low quality")
    for name, n, ty in (
        ("GT", 1, "String"),
        ("DP", 1, "Integer"),
        ("AD", "R", "Integer"),
        ("AF", "A", "Float"),
        ("PS", 1, "Integer"),
    ):
        h.formats.add(name, n, ty, name)
    return h


def site(h, pos=100, alt=("G",), contig="chr1", filt="PASS"):
    r = h.new_record(contig=contig, start=pos - 1, alleles=("A", *alt), filter=filt)
    r.samples[0]["GT"] = (0, 1)
    r.samples[1]["GT"] = (1, 1)
    r.samples[0]["DP"] = 30
    r.samples[1]["DP"] = 5
    return r


def test_filtered_calls_and_masked_dosage_survive_a_single_pass():
    h = header()
    a = site(h)
    b = site(h, 102, ("C", "T"))
    b.samples["s1"]["GT"] = (1, 2)
    b.samples[0]["DP"] = 3
    b.samples[0]["AD"] = (1, 1, 1)
    source = [a, site(h, alt=("C",), filt="q20"), site(h, 101, filt=None), b]
    (unfiltered,) = GenotypePanel.decode(source, genome_build="GRCh38")
    assert unfiltered.filters.tolist() == ["PASS", "q20", ".", "PASS"]
    seen = []

    def kept():
        for rec in source:
            if tuple(rec.filter) == ("PASS",):
                for sample in rec.samples.values():
                    if sample["DP"] < 20:
                        sample["GT"] = (None, None)
                seen.append(rec.pos)
                yield rec

    (batch,) = GenotypePanel.decode(kept(), genome_build="GRCh38", samples=h.samples)
    assert seen == [100, 102]
    assert batch.samples == ("s1", "s2")
    assert batch.alt.tolist() == ["G", "C,T"]
    assert batch.pos.tolist() == seen
    np.testing.assert_equal(batch.dosage(1), [[1, np.nan], [np.nan, np.nan]])
    assert batch.field("DP").tolist() == [["30", "5"], ["3", "5"]]
    assert batch.field("AD")[1, 0] == "1,1,1"
    assert batch.called.tolist() == [[True, False], [False, False]]


def test_preserve_record_order_repeats_and_one_contig_per_batch():
    h = header()
    rec = site(h)
    records = [rec, site(h, 98), rec, site(h, 35, contig="chr2"), rec.copy()]
    result = list(GenotypePanel.decode(records, genome_build="GRCh38", batch_size=2))
    assert [(b.chrom, b.pos.tolist()) for b in result] == [
        ("chr1", [100, 98]),
        ("chr1", [100]),
        ("chr2", [35]),
        ("chr1", [100]),
    ]
    assert list(GenotypePanel.decode(iter(()), genome_build="GRCh38")) == []


def test_slices_materialized_before_next_record():
    h = header()
    r = site(h)

    def gen():
        yield r
        r.samples[0]["GT"] = (1, 1)
        yield r
        raise RuntimeError("do not pre-read")

    stream = GenotypePanel.decode(gen(), batch_size=2, genome_build="GRCh38")
    assert next(stream).dosage().tolist() == [[1, 2], [2, 2]]
    stream.close()


def test_phase_variable_ploidy_and_sample_selection():
    h = header()
    r = site(h, alt=("C", "G"))
    r.samples[0]["GT"] = (2, 1)
    r.samples[0].phased = True
    r.samples[0]["PS"] = 71
    r.samples[1]["GT"] = (0,)
    r.samples[1]["AF"] = (0.12345678, 0.7)
    samples = np.array(["s2", "s1"])
    batches = GenotypePanel.decode([r], genome_build="GRCh38", samples=samples)
    samples[0] = "s1"
    (b,) = batches
    assert b.samples == ("s2", "s1")
    assert b.gt.tolist() == [[[0, -2], [2, 1]]]
    assert b.phased.tolist() == [[False, True]]
    assert b.field("PS")[0, 1] == "71"
    assert b.dosage(2).tolist() == [[0, 1]]
    assert b.field("AF")[0, 0] == str(r).strip().split("\t")[-1].split(":")[-1]


@pytest.mark.parametrize("fmt", ["w", "wb"])
def test_unindexed_record_stream_uses_supplied_handle(tmp_path, fmt):
    h = header()
    src = tmp_path / ("plain.bcf" if fmt == "wb" else "plain.vcf")
    with pysam.VariantFile(str(src), fmt, header=h) as f:
        for p in (99, 100, 101):
            f.write(site(h, p))
    with pysam.VariantFile(str(src)) as reader:
        next(reader)
        stream = GenotypePanel.decode(
            reader, genome_build="GRCh38", samples=iter(["s1"]), batch_size=1
        )
        assert next(stream).pos.tolist() == [100]
        stream.close()
        assert next(reader).pos == 101


def test_invalid_header_sample_or_coordinate():
    h = header()
    r = site(h)
    for records in ([r, site(header())], [site(h, 1001)]):
        with pytest.raises(ValueError):
            list(GenotypePanel.decode(records, genome_build="GRCh38"))
    with pytest.raises(ValueError):
        list(GenotypePanel.decode([r], genome_build="GRCh37"))
    with pytest.raises(TypeError, match="VariantRecord"):
        list(GenotypePanel.decode([r, str(r)], genome_build="GRCh38"))
    for samples in (
        "s1",
        {"s1"},
        {"s1": 4},
        np.asarray([["s1"]]),
        ["s1", "s1"],
        ["s3"],
        [],
        ["s1", 1],
    ):
        with pytest.raises(ValueError):
            list(GenotypePanel.decode([r], genome_build="GRCh38", samples=samples))
    for size in (False, 0, -1, 1.1):
        with pytest.raises(ValueError):
            GenotypePanel.decode([r], genome_build="GRCh38", batch_size=size)

    def changed():
        yield r
        h.add_meta("reference", "GRCh37")
        yield r

    with pytest.raises(ValueError, match="header"):
        list(GenotypePanel.decode(changed(), genome_build="GRCh38"))


def test_header_selection_also_works_on_indexed_input(tmp_path):
    h = header()
    path = tmp_path / "cohort.vcf.gz"
    with pysam.VariantFile(str(path), "wz", header=h) as out:
        out.write(site(h))
    pysam.tabix_index(str(path), preset="vcf")
    for samples in [h.samples, np.array(["s2", "s1"]), iter(["s1"])]:
        with GenotypePanel(path, samples=samples, genome_build="GRCh38") as indexed:
            (disk,) = indexed.batches()
            with pysam.VariantFile(str(path)) as f:
                (live,) = GenotypePanel.decode(
                    f, samples=indexed.samples, genome_build="GRCh38"
                )
            for attr in ("gt", "phase", "pos", "ids", "filters", "ref", "alt"):
                np.testing.assert_equal(getattr(live, attr), getattr(disk, attr))
            assert live.samples == disk.samples


def test_discover_live_input():
    matches = python_matches("pysam VariantRecord")
    assert "GenotypePanel.decode" in matches["genomi.GenotypePanel"]
    assert "Callsets.decode" in matches["genomi.Callsets"]
