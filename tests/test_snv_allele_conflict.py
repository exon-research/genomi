"""Genotypes can only be compared after decoding the source ALT vector."""

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.snv_observations import SnvObservationAudit


def test_conflict_is_about_alleles_and_filter_status(tmp_path):
    source = tmp_path / "calls.vcf"
    source.write_text(
        "##fileformat=VCFv4.2\n"
        '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\ts\n"
        "chr1\t1\t.\tA\tC,G\t.\tPASS\t.\tGT\t1/2\n"
        "chr1\t1\t.\tA\tC,T\t.\tPASS\t.\tGT\t1/2\n"
        "chr1\t2\t.\tA\tC,G\t.\tPASS\t.\tGT\t0/1\n"
        "chr1\t2\t.\tA\tG,C\t.\tPASS\t.\tGT\t0/2\n"
        "chr1\t3\t.\tA\tC\t.\tPASS\t.\tGT\t0/1\n"
        "chr1\t3\t.\tA\tC\t.\tPASS\t.\tGT\t1/0\n"
        "chr1\t4\t.\tA\tC\t.\tPASS\t.\tGT\t1/1\n"
        "chr1\t4\t.\tA\tC\t.\tLowQual\t.\tGT\t1/1\n"
    )
    path = tmp_path / "source.sqlite"
    create_active_genome_index(source, path)
    reader = open_reader(
        path, need=ActiveGenomeIndexNeed.VARIANT, genome_build="GRCh38"
    )
    audit = SnvObservationAudit()
    ((chrom, alleles),) = reader.iter_observed_snv_alleles_by_chrom(audit=audit)
    assert chrom == "chr1"
    assert [alleles[p, "A", "C"].has_conflict for p in range(1, 5)] == [
        True,
        False,
        False,
        True,
    ]
    assert audit.conflicting_snv_alleles == 2
