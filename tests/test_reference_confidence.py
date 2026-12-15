"""Reference confidence is conditional on the evidence at each queried base."""

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    append_reference_pass,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.genotype_qc import assess_region_callability_from_agi
from genomi.active_genome_index.vcf import iter_records


def build(tmp_path, *rows, deferred=False):
    source = tmp_path / "reference.g.vcf"
    source.write_text(
        "##fileformat=VCFv4.5\n##reference=GRCh38\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
        + "".join(row.replace(" ", "\t") + "\n" for row in rows)
    )
    path = tmp_path / "reference.sqlite"
    create_active_genome_index(source, path, defer_reference=deferred)
    if deferred:
        append_reference_pass(path)
    return open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)


@pytest.mark.parametrize("deferred", [False, True])
def test_minimum_depth_and_missing_evidence_persist_across_adjacent_blocks(tmp_path, deferred):
    # First two anonymous blocks are reduced from the NA12878 example in
    # https://gatk.broadinstitute.org/hc/en-us/articles/360035531812-GVCF-Genomic-Variant-Call-Format
    reader = build(
        tmp_path,
        "20 10001567 . A <NON_REF> . . END=10001616 GT:DP:GQ:MIN_DP 0/0:38:99:34",
        "20 10001617 . C <NON_REF> . . END=10001627 GT:DP:GQ:MIN_DP 0/0:39:99:37",
        "20 10001628 . G <NON_REF> . . END=10001629;DP=200 GT:DP:GQ 0/0:.:99",
        "20 10001630 . A <NON_REF> . . END=10001631 GT:DP:GQ 0/0:41:.",
        deferred=deferred,
    )
    records = reader.query_region("20", 10001567, 10001631)
    assert [(r["depth"], r["genotype_quality"]) for r in records] == [
        (34, 99), (37, 99), (None, 99), (41, None)
    ]
    assert records[0]["sample"]["DP"] == "38"
    sites = [("20", pos) for pos in [10001616, 10001617, 10001629, 10001631]]
    assert [r["state"] for r in reader.classify_site_calls(sites, min_depth=35)] == [
        "low_quality_call", "called", "low_quality_call", "low_quality_call"
    ]
    for pos, ref, status in [
        (10001567, "A", "weak"), (10001617, "C", "not_observed"),
        (10001628, "G", "unknown"), (10001630, "A", "unknown"),
    ]:
        result = reader.resolve_locus_genotype("20", pos, ref, "T", min_depth=35)
        assert result["support_status"] == status
        assert result["sample_observation"]["reference_call_supported"] == (status == "not_observed")
    result = assess_region_callability_from_agi(
        reader.agi_path, "20:10001567-10001631", min_depth=35
    )
    assert result["segments"] == [{"start": 10001617, "end": 10001627}]
    assert result["callability_status"] == "unknown_missing_depth"
    assert not result["can_support_negative_or_reference_claim"]


@pytest.mark.parametrize("blocker", [
    "1 150 . C T . PASS . GT:DP:GQ 0/.:30:90",
    "1 150 . C T . PASS . GT:DP:GQ 0/1:30:90",
    "1 150 . C T . LowQual . GT:DP:GQ 0/0:30:90",
    "1 150 . C T . PASS . GT:DP:GQ:FT 0/0:30:90:LowQual",
    "1 150 . C T . PASS . GT:DP:GQ 0/0:30:1",
])
def test_overlapping_evidence_blocks_whole_region_reference_claim(tmp_path, blocker):
    reader = build(
        tmp_path, "1 100 . A <*> . PASS END=199 GT:DP:GQ 0/0:30:90", blocker,
    )
    result = assess_region_callability_from_agi(reader.agi_path, "1:100-199", limit=2)
    assert result["covered_fraction"] == 0.99
    assert result["segments"] == [{"start": 100, "end": 149}, {"start": 151, "end": 199}]
    assert not result["can_support_negative_or_reference_claim"]
    assert result["evidence_class"] == "callability_not_supported"
    support = reader.resolve_locus_genotype("1", 150, "C", "T")
    assert not support["sample_observation"]["reference_call_supported"]
    clipped = assess_region_callability_from_agi(reader.agi_path, "1:100-199", limit=1)
    assert clipped["callability_status"] == "unknown_truncated"


def test_sample_length_is_inclusive_and_does_not_borrow_site_end(tmp_path):
    reader = build(
        tmp_path,
        "1 10 . A <*> . PASS END=100 GT:DP:GQ:LEN 0/0:30:90:4",
        "1 20 . G <NON_REF> . PASS . GT:DP:GQ:LEN 0/0:30:90:2",
        "1 30 . G <NON_REF> . PASS END=34 GT:DP:GQ:LEN 0/0:30:90:.",
    )
    assert [r.end for r in iter_records(tmp_path / "reference.g.vcf")] == [13, 21, 34]
    assert reader.coverage("1", 1, 100)["segments"] == [
        {"start": 10, "end": 13}, {"start": 20, "end": 21}, {"start": 30, "end": 34}
    ]


def test_structural_event_span_does_not_supply_reference_calls(tmp_path):
    reader = build(
        tmp_path,
        "1 100 . A <DEL> . PASS END=140 GT:DP:GQ 0/0:30:90",
        "1 200 . C <NON_REF> . PASS END=250 GT:DP:GQ 0/0:30:90",
        "1 210 . G <DEL> . PASS END=230 GT:DP:GQ 0/1:30:90",
    )
    assert reader.coverage("1", 100, 250)["segments"] == [
        {"start": 100, "end": 100}, {"start": 200, "end": 209}, {"start": 231, "end": 250}
    ]
    states = reader.classify_site_calls([("1", pos) for pos in (100, 110, 210, 225, 231)])
    assert [row["state"] for row in states] == [
        "called", "no_record", "called", "overlapping_variant", "called"
    ]


def test_sample_filter_qualifies_each_genotype_independently_of_the_site(tmp_path):
    reader = build(
        tmp_path,
        "1 100 . A G . PASS . GT:DP:GQ:FT 1/1:30:90:LowQual",
        "1 101 . A G . PASS . GT:DP:GQ:FT 1/1:50:90:LowQual",
        "1 101 . A G . PASS . GT:DP:GQ:FT 0/1:25:60:PASS",
        "1 102 . A G . PASS . GT:DP:GQ:FT 0/1:25:60:.",
    )
    assert [r["state"] for r in reader.classify_site_calls([("1", pos) for pos in (100, 101, 102)])] == [
        "low_quality_call", "called", "called"
    ]
    for pos, status, count, ft in [
        (100, "weak", 2, "LowQual"), (101, "supported", 1, "PASS"), (102, "supported", 1, ".")
    ]:
        result = reader.resolve_locus_genotype("1", pos, "A", "G")
        assert result["support_status"] == status
        observation = result["sample_observation"]
        assert observation["alt_allele_count"] == count
        assert observation["source_record"]["genotype_filter"] == ft


def test_block_without_positive_minimum_depth_cannot_supply_panel_dosage(tmp_path):
    reader = build(
        tmp_path,
        "1 100 . A <NON_REF> . PASS END=110 GT:DP:GQ:MIN_DP 0/0:20:1:0",
        "1 111 . C <NON_REF> . PASS END=120 GT:DP:GQ:MIN_DP 0/0:20:40:18",
    )
    panel = [
        dict(variant_index=i, chrom="1", pos=pos, reference_allele=ref,
             effect_allele=ref, other_allele="T", effect_weight=1)
        for i, (pos, ref) in enumerate(((100, "A"), (103, "G"), (115, "G")))
    ]
    anchor, interior, supported = reader.dosage_for_variants(panel)
    for gap in (anchor, interior):
        assert (gap["status"], gap["reason"]) == ("missing", "zero_depth_reference_block")
    assert supported["effect_allele_dosage"] == 2
