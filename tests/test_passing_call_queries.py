"""Sample filters must apply before choosing a representative or a page."""

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)


@pytest.fixture
def reader(tmp_path):
    source = tmp_path / "mixed.vcf"
    source.write_text(
        "##fileformat=VCFv4.3\n##reference=GRCh38\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
        "chr1\t10\trs10\tA\tC\t.\tPASS\t.\tGT:FT:GQ\t0/1:LowQual:10\n"
        "chr1\t10\trs10\tA\tC\t.\tPASS\t.\tGT:FT:GQ\t0/1:PASS:80\n"
        "chr1\t20\tmarker;rs20\tAAA\tA\t.\tPASS\t.\tGT:FT\t0/1:LowDP;LowGQ\n"
        "chr1\t30\trs30\tA\tT\t.\t.\t.\tGT:FT\t1/1:.\n"
        "chr1\t40\trs40\tA\tG\t.\tFAIL\t.\tGT:FT\t1/1:PASS\n"
        "chr1\t50\trs50\tA\tG\t.\tPASS\t.\tGT\t1/1\n"
    )
    path = tmp_path / "mixed.sqlite"
    create_active_genome_index(source, path, parallel_workers=1)
    return open_reader(path, need=ActiveGenomeIndexNeed.VARIANT)


def test_anchor_filter_precedes_independent_limits(reader):
    rows = reader.query_anchors(["rs10", ("1", 10), "rs20", "rs40"], limit=1, pass_only=True)
    assert [[row["genotype_quality"] for row in group] for group in rows] == [[80], [80], [], []]
    assert reader.query_variant("1", 10, "A", "C", limit=1, pass_only=True)[0]["genotype_quality"] == 80
    assert reader.query_region("1", 21, 22, pass_only=True) == []
    assert reader.query_region("1", 10, 10, limit=1, pass_only=True)[0]["genotype_quality"] == 80
    assert [row["sample"]["FT"] for row in reader.query_rsid("rs10")] == ["LowQual", "PASS"]


def test_interval_filter_precedes_deduplication_and_paging(reader):
    targets = [("1", 10, 10), ("chr1", 21, 50), ("1", 30, 50)]
    rows = reader.query_interval_variants(targets, skip=0, limit=2)
    assert [(row["pos"], row["genotype_quality"]) for row in rows] == [(10, 80), (30, None)]
    assert [row["pos"] for row in reader.query_interval_variants(targets, skip=2, limit=2)] == [50]


def test_pass_variant_batches_filter_samples_before_identifier_expansion(reader):
    rows = {
        key: [row["genotype_quality"] for row in group]
        for batch in reader.iter_pass_variant_rsid_batches(batch_size=10)
        for key, group in batch.items()
    }
    assert rows == {"rs10": [80], "rs30": [None], "rs50": [None]}
