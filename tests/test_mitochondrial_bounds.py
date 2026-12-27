"""Coordinate scope is separate from identifying the assembly by contig length."""

import pysam
import pytest

from genomi import Callsets, GenotypePanel
from genomi.active_genome_index.coordinate_build import ContigBounds
from genomi.runtime.static_dependencies import infer_genome_build_from_metadata


@pytest.mark.parametrize("build", ["GRCh37", "GRCh38"])
@pytest.mark.parametrize("name", ["M", "MT", "chrM", "chrMT"])
def test_no_declared_length(build, name):
    h = pysam.VariantHeader()
    h.contigs.add(name)
    h.add_sample("a")
    h.formats.add("GT", 1, "String", "Genotype")

    def record(pos):
        r = h.new_record(contig=name, start=pos - 1, alleles=("C", "T"))
        r.samples[0]["GT"] = (1,)
        return r

    (batch,) = GenotypePanel.decode([record(16569)], genome_build=build)
    assert batch.gt.tolist() == [[[1]]]
    with pytest.raises(ValueError, match="outside_assembly_contig"):
        list(GenotypePanel.decode([record(16570)], genome_build=build))
    assert (
        infer_genome_build_from_metadata([f"##contig=<ID={name},length=16569>"]) is None
    )


def test_declared_legacy_sequence_and_unknown_build():
    lines = ["##contig=<ID=chrM,length=16571>"]
    legacy = ContigBounds(lines, "GRCh37")
    assert legacy.exclusion("chrM", 16571) is None
    assert legacy.exclusion("chrM", 16572) == "outside_declared_contig"
    assert (
        ContigBounds(lines, "GRCh38").exclusion("chrM", 16570)
        == "outside_assembly_contig"
    )
    assert ContigBounds([], None).exclusion("chrM", 16570) is None
    assert ContigBounds([], "GRCh38").exclusion("chrUn_x", 200000000) is None
    assert infer_genome_build_from_metadata(lines) is None


def test_indexed_queries_and_past_end_records(tmp_path):
    path = tmp_path / "sample.vcf.gz"
    header = (
        "##fileformat=VCFv4.2\n##reference=GRCh38\n##contig=<ID=chrM>\n"
        '##FORMAT=<ID=GT,Number=1,Type=String,Description="GT">\n'
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\ts\n"
    )
    with pysam.BGZFile(str(path), "wb") as f:
        f.write(header.encode())
        for pos in (16569, 16573):
            f.write(f"chrM\t{pos}\t.\tG\tC\t.\tPASS\t.\tGT\t1\n".encode())
    pysam.tabix_index(str(path), preset="vcf")
    with GenotypePanel(path, genome_build="GRCh38") as src:
        with pytest.raises(ValueError, match="outside_assembly_contig"):
            list(src.batches())
    with Callsets({"case": path}, genome_build="GRCh38") as src:
        assert src.query("MT", 16569)["case"]["coverage_state"] == "data_returned"
        site = src.query("MT", 16570)["case"]
        assert site["reason"] == "outside_assembly_contig"
        assert site["coverage_state"] == "out_of_scope_for_input"
