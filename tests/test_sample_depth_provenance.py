"""Only measurements in a sample's own FORMAT column can support its depth."""

import pytest

from genomi.active_genome_index.vcf import iter_sample_records
from tests.test_reference_confidence import build


@pytest.mark.parametrize("annotation", ["DP=724", "DP4=92,101,7,3", "DP=8;DP4=1,2,2,3"])
def test_annotated_depth_never_establishes_sample_support(tmp_path, annotation):
    agi = build(tmp_path, f"1 120 rs120 G T . PASS {annotation} GT:GQ 0/1:75")
    call = agi.resolve_locus_genotype("1", 120, "G", "T")
    assert call["support_status"] == "unknown"
    assert call["sample_observation"]["alt_allele_count"] == 1
    assert call["sample_observation"]["depth"] is None
    assert agi.query_rsid("rs120")[0]["info_raw"] == annotation


@pytest.mark.parametrize(("fields", "actual"), [
    ("0/1:0:10,14", 0),
    ("0/1:11:10,14", 11),
    ("0/1:.:10,14", 24),
    ("0/1:.:10,.", None),
    ("0/1:.:10,14,2", None),
    ("1/1:.:.", None),
    ("0/0:.:.", None),
    ("./.:.:.", None),
])
def test_shared_annotation_does_not_fill_another_samples_depth(tmp_path, fields, actual):
    path = tmp_path / "two.vcf"
    path.write_text(
        "##fileformat=VCFv4.3\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS1\tS2\n"
        f"1\t240\t.\tG\tT\t.\tPASS\tDP=520\tGT:DP:AD\t1/1:23:0,23\t{fields}\n"
    )
    first, second = iter_sample_records(path)
    assert (first.depth, second.depth) == (23, actual)


def test_sample_likelihoods_and_block_minimum_remain_independent(tmp_path):
    agi = build(
        tmp_path,
        "1 210 rs210 T C . PASS DP=200 GT:AD:PL 0/1:16,18:50,0,91",
        "1 230 rs230 G T . PASS DP=400 GT:PL 1/1:200,36,0",
        "1 240 . G <NON_REF> . PASS END=245;DP=500 GT:GQ:DP:MIN_DP 0/0:80:45:4",
    )
    first = agi.resolve_locus_genotype("1", 210, "T", "C")
    second = agi.resolve_locus_genotype("1", 230, "G", "T")
    assert (first["support_status"], first["sample_observation"]["depth"]) == ("supported", 34)
    assert (second["support_status"], second["sample_observation"]["genotype_quality"]) == ("unknown", 36)
    block = agi.resolve_locus_genotype("1", 240, "G", "T")
    assert block["sample_observation"]["depth"] == 4
    assert block["support_status"] == "weak"
