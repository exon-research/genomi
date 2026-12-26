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


@pytest.mark.parametrize("metric", ["", "-1", "2147483648", "4_000", "1.2", "1e2", "2" * 24])
def test_malformed_numeric_measurements_do_not_supply_confidence(tmp_path, metric):
    agi = build(
        tmp_path,
        f"1 71 . A C . PASS DP=20 GT:DP:AD:GQ 0/1:{metric}:11,19:38",
        f"1 72 . A C . PASS DP=20 GT:DP:PL:GQ 0/1:37:80,0,98:{metric}",
        f"1 73 . A C . PASS . GT:DP:PL 0/1:39:60,0,{metric}",
        f"1 74 . A <NON_REF> . PASS END=80 GT:DP:GQ:MIN_DP 0/0:40:53:{metric}",
        f"1 82 . A <NON_REF> . PASS END=90 GT:DP:GQ:MIN_DP 0/0:{metric}:53:40",
    )
    for pos, field in ((71, "depth"), (72, "genotype_quality"), (73, "genotype_quality"), (74, "depth"), (82, "depth")):
        result = agi.resolve_locus_genotype("1", pos, "A", "C")
        assert result["support_status"] == "unknown"
        assert result["sample_observation"][field] is None


@pytest.mark.parametrize("keys,values", [
    ("GT:DP:DP:GQ", "0/1:0:90:46"),
    ("GT:DP:GQ:GQ", "0/1:94:2:95"),
    ("GT:GT:DP:GQ", "0/0:1/1:93:94"),
])
def test_ambiguous_format_cannot_select_the_last_measurement(tmp_path, keys, values):
    with pytest.raises(ValueError, match="FORMAT keys must be unique"):
        build(tmp_path, f"1 6 . C T . PASS . {keys} {values}")


def test_valid_measurement_boundaries_and_missing_value_fallback(tmp_path):
    agi = build(
        tmp_path,
        "1 41 . C T . PASS . GT:DP:GQ 0/1:2147483647:+70",
        "1 42 . C T . PASS . GT:DP:AD:GQ:PL 0/1:.:12,14:.:70,0,80",
    )
    for pos, expected in ((41, 2147483647), (42, 26)):
        value = agi.resolve_locus_genotype("1", pos, "C", "T")
        assert value["support_status"] == "supported"
        assert value["sample_observation"]["depth"] == expected
        assert value["sample_observation"]["genotype_quality"] == 70


def test_trailing_missing_sample_fields_can_be_omitted_but_extra_fields_have_no_identity(tmp_path):
    from genomi.active_genome_index.sample_fields import sample_metrics

    assert sample_metrics("GT:DP:GQ", "1/1:12") == ("1/1", 12, None)
    with pytest.raises(ValueError, match="more values than FORMAT keys"):
        build(tmp_path, "1 42 . C T . PASS . GT:DP:GQ 1/1:92:84:1")


@pytest.mark.parametrize("keys,values", [
    ("GT::DP:GQ", "0/1:2:37:90"),
    ("GT:DP:GQ:", "0/1:37:90:2"),
    ("DP:GT:GQ", "37:0/1:90"),
    ("GT:DP:2B:GQ", "0/1:37:2:90"),
    ("GT:.:GQ", "0/1:37:90"),
])
def test_invalid_format_layout_cannot_authorize_a_call(tmp_path, keys, values):
    with pytest.raises(ValueError, match="FORMAT"):
        build(tmp_path, f"1 20 . C T . PASS . {keys} {values}")


def test_vcf_integer_signs_apply_to_vector_and_scalar_fields(tmp_path):
    agi = build(
        tmp_path,
        "1 52 . C T . PASS . GT:_tag.1:DP:GQ 0/1:any:+0:-00",
        "1 53 . C T . PASS . GT:AD:PL 0/1:+15,000000000023:80,-0,+60",
        "1 54 . C T . PASS . GT:AD:GQ 0/1:+16,-1:45",
    )
    for pos, expected in ((52, (0, 0)), (53, (38, 60)), (54, (None, 45))):
        result = agi.resolve_locus_genotype("1", pos, "C", "T")
        value = result["sample_observation"]
        assert (value["depth"], value["genotype_quality"]) == expected
    with agi.locus_genotypes() as panel:
        depths = panel.resolve_locus_genotype("1", 53, "C", "T", include_allele_depths=True)["allele_depths"]
    assert depths["AD"] == {"target": 23, "total": 38, "fraction": 23 / 38}
