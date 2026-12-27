"""Local overlapping windows preserve actual VCF and BCF records."""

import os
from pathlib import Path

import numpy as np
import pysam
import pysam.bcftools
import pytest

from genomi import Callsets, GenotypePanel, VariantWindows, project_haplotypes
from genomi._python_api import python_matches

HEADER = """##fileformat=VCFv4.3
##reference=GRCh38
##contig=<ID=chr1,length=500000>
##contig=<ID=chr2,length=500000>
##INFO=<ID=END,Number=1,Type=Integer,Description="End">
##FILTER=<ID=low,Description="Low">
##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
##FORMAT=<ID=PS,Number=1,Type=Integer,Description="Phase set">
#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tA\tB
"""
ROWS = """chr1\t1\tfirst\tA\tG\t.\tPASS\t.\tGT\t1/1\t./.
chr1\t98\tlong\tC\t<NON_REF>\t.\tPASS\tEND=20002\tGT\t0/0\t0/0
chr1\t99\tshort\tATA\tA\t.\tPASS\t.\tGT\t0/1\t1/1
chr1\t101\tvar\tA\tC,G\t.\tlow\t.\tGT:PS\t0|2:2\t1|.:3
chr1\t101\tvar\tA\tC,G\t.\tlow\t.\tGT:PS\t0|2:2\t1|.:3
chr1\t16384\tedge\tAG\tA\t.\tPASS\t.\tGT\t./1\t0/1
chr1\t30002\tlast\tA\tC,G\t.\tPASS\t.\tGT:PS\t0|2:1\t1|0:1
chr2\t101\tother\tA\tT\t.\tPASS\t.\tGT\t1/1\t0/0
"""


@pytest.fixture(params=("tbi", "csi", "bcf"))
def source(tmp_path, request):
    vcf = tmp_path / "cohort.vcf"
    vcf.write_text(HEADER + ROWS)
    if request.param == "bcf":
        bcf = tmp_path / "cohort.bcf"
        with pysam.VariantFile(str(vcf)) as src:
            with pysam.VariantFile(str(bcf), "wb", header=src.header) as dst:
                for record in src:
                    dst.write(record)
        pysam.bcftools.index(str(bcf))
        return bcf
    return Path(pysam.tabix_index(str(vcf), preset="vcf", csi=request.param == "csi"))


@pytest.mark.parametrize("limit", (1, 100))
def test_overlaps_duplicates_and_coordinates_match_native_reader(source, limit):
    with VariantWindows(source, max_records=limit) as windows:
        with pysam.VariantFile(str(source)) as direct:
            for chrom, left, right in [
                ("chr1", 0, 1),
                ("chr1", 97, 101),
                ("chr1", 100, 101),
                ("chr1", 101, 102),
                ("chr1", 16384, 16385),
                ("chr1", 20001, 20002),
                ("chr1", 20002, 20003),
                ("chr1", 16382, 30002),
                ("chr1", 16383, 16384),
                ("chr2", 98, 120),
                ("chr1", 97, 98),
                ("chr1", 25000, 25010),
            ]:
                seen = list(map(str, windows.fetch(chrom, left, right)))
                assert seen == list(map(str, direct.fetch(chrom, left, right)))
        assert list(windows.fetch("chr1", 100, 100)) == []


@pytest.mark.parametrize("limit", (1, 100))
def test_live_record_edits_are_local_to_one_consumer(source, limit):
    with VariantWindows(source, max_records=limit) as windows:
        query = ("chr1", 97, 102)
        first = windows.fetch(*query)
        assert next(first).id == "long"
        rows = list(windows.fetch(*query))
        rows[2].samples["A"]["GT"] = (1, 1)
        rows[2].id = "edited"
        rows[2].filter.clear()
        new = list(first)
        assert [r.id for r in new] == ["short", "var", "var"]
        again = list(windows.fetch(*query))
        assert again[2].samples["A"]["GT"] == (0, 2)
        assert list(again[2].filter) == ["low"]
        assert new[1].samples["A"]["GT"] == (0, 2)
        assert [str(r) for r in again[1:]] == [str(r) for r in new]


def test_consume_records_in_python_and_in_genomi(source):
    with VariantWindows(source) as windows:
        decode = Callsets.decoder(windows.header, genome_build="GRCh38", sample="B")
        group = decode(windows.fetch("chr1", 30000, 30003), "1", 30001, 30003)
        assert project_haplotypes(group, "TAT").pairs == (("TAT", "TCT"),)
        (batch,) = GenotypePanel.decode(
            windows.fetch("chr1", 30000, 30003), genome_build="GRCh38"
        )
        assert batch.samples == ("A", "B")
        assert batch.gt.tolist() == [[[0, 2], [1, 0]]]
        assert [r.id for r in windows.fetch("chr1", np.int64(30000), 30003)] == ["last"]


def test_close_releases_pending_queries(source):
    reader = VariantWindows(source)
    stream = reader.fetch("chr1", 0, 500)
    assert next(stream).id == "first"
    reader.close()
    assert list(stream) == []
    with pytest.raises(ValueError, match="closed"):
        reader.fetch("chr1", 0, 1)
    reader.close()


def test_changed_pair_and_changed_header(source):
    with VariantWindows(source) as v:
        (row,) = v.fetch("chr1", 0, 2)
        row.header.add_sample("C")
        with pytest.raises(ValueError, match="header"):
            v.fetch("chr1", 0, 2)
    with VariantWindows(source) as v:
        assert list(v.fetch("chr1", 0, 2))
        st = source.stat()
        os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 1))
        with pytest.raises(ValueError, match="changed"):
            v.fetch("chr1", 0, 2)


def test_require_valid_selection(source):
    for option in ({"window_size": 0}, {"max_records": False}, {"max_records": 2.5}):
        with pytest.raises(ValueError):
            VariantWindows(source, **option)
    with VariantWindows(source) as v:
        for query in [
            ("1", 0, 4),
            ("chr1", -1, 1),
            ("chr1", 2, 1),
            ("chr1", True, 2),
            ("chr1", 1, 1.5),
            ("chr1", 0, 2**31),
            ("chr1\0bad", 0, 50),
        ]:
            with pytest.raises(ValueError):
                v.fetch(*query)
    assert "VariantWindows" in python_matches("pysam cache")["genomi.VariantWindows"]


def test_require_index_and_check_age(source):
    future = source.stat().st_mtime_ns + 5_000_000_000
    os.utime(source, ns=(future, future))
    with pytest.raises(ValueError, match="older"):
        VariantWindows(source)
    with VariantWindows(source, allow_older_index=True) as reader:
        assert list(reader.fetch("chr1", 0, 2))
    (index,) = source.parent.glob(f"{source.name}.*")
    index.unlink()
    with pytest.raises(ValueError, match="index"):
        VariantWindows(source)


@pytest.mark.parametrize("csi", [False, True])
@pytest.mark.parametrize("info", ["SVLEN=16384", "END=16385", "SVLEN=16384;END=16385"])
def test_symbolic_span_matches_the_index_independent_of_cache_history(
    tmp_path, csi, info
):
    vcf = tmp_path / "sv.vcf"
    header = HEADER.replace("VCFv4.3", "VCFv4.5").replace(
        "#CHROM", '##INFO=<ID=SVLEN,Number=A,Type=Integer,Description="Length">\n#CHROM'
    )
    vcf.write_text(
        header
        + f"chr1\t1\tdel\tA\t<DEL>\t.\tPASS\t{info}\tGT\t0/1\t0/0\n"
        + "chr1\t100\tsnv\tA\tC\t.\tPASS\t.\tGT\t0/1\t1/1\n"
    )
    path = pysam.tabix_index(str(vcf), preset="vcf", csi=csi)
    query = ("chr1", 16384, 16385)
    with pysam.VariantFile(path) as src:
        indexed = list(map(str, src.fetch(*query)))
    for cap in (1, 100):
        with VariantWindows(path, max_records=cap) as windows:
            assert list(map(str, windows.fetch(*query))) == indexed
            assert len(list(windows.fetch("chr1", 0, 16385))) == 2
            assert list(map(str, windows.fetch(*query))) == indexed
