"""Quality decisions from synthetic callsets and PGP-HMS-shaped consumer exports."""

import pytest

from genomi.active_genome_index._agi_schema import _upsert_metadata, connect_existing
from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    append_reference_pass,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.genotype_qc import assess_region_callability_from_agi
from genomi.active_genome_index.source_intake import parse_source
from genomi.active_genome_index.source_intake.agi_store import _BUNDLE_ROW_VERSION
from genomi.active_genome_index.source_intake.arrays import SUPPORTED_CONSUMER_ARRAY_FORMATS
from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin


def _build(tmp_path, rows, *, header, agi_format, deferred=False):
    vcf = tmp_path / "sample.vcf"
    vcf.write_text(
        f"##fileformat=VCFv4.3\n##reference=GRCh38\n{header}\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
        + "".join(row.replace(" ", "\t") + "\n" for row in rows)
    )
    path = tmp_path / "index.sqlite"
    create_active_genome_index(vcf, path, source_format=agi_format, defer_reference=deferred)
    if agi_format == "genome":
        # These direct observations are synthetic VCF rows, bypassing the bundle writer.
        with connect_existing(path) as db:
            _upsert_metadata(db, "bundle_row_version", _BUNDLE_ROW_VERSION)
    if deferred:
        append_reference_pass(path)
    return open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)


@pytest.mark.parametrize(("header", "agi_format", "alt", "gt", "gq", "deferred"), [
    ("##source=Sequencing.com", "vcf", ".", "0", 0, False),
    ("##dataAnalysisProvider=Sequencing.com", "gvcf", "<*>", "0|0", 0, True),
    ("##source=GATK", "gvcf", "<NON_REF>", "0/0", 28, False),
    ("##DRAGENCommandLine=<ID=dragen>", "gvcf", "<NON_REF>", "0/0", 26, True),
])
def test_block_depth_is_limited_only_when_minimum_is_the_sole_issue(
    tmp_path, header, agi_format, alt, gt, gq, deferred
):
    reader = _build(tmp_path, [
        f"X {pos} . A {alt} . PASS END={pos + 9} GT:DP:GQ:MIN_DP {gt}:28:{gq}:{minimum}"
        for pos, minimum in [(10, 7), (20, 8), (30, 9), (40, 10)]
    ], header=header, agi_format=agi_format, deferred=deferred)
    sites = [("X", pos) for pos in [10, 29, 35, 40]]
    calls = reader.classify_site_calls(sites)
    assert [r["state"] for r in calls] == ["low_quality_call"] * 3 + ["called"]
    assert [r["issue"] for r in calls[:3]] == [
        "low_block_minimum_depth", "limited_reference_block_depth", "limited_reference_block_depth",
    ]
    assert [r["state"] for r in reader.classify_site_calls(sites, min_depth=8)] == [
        "low_quality_call", "called", "called", "called",
    ]
    locus = reader.resolve_locus_genotype("X", 20, "A", "G")
    assert locus["site_observation"]["limitation"] == "limited_reference_block_depth"
    assert locus["support_status"] == "weak"
    region = assess_region_callability_from_agi(reader.agi_path, "X:10-49")
    assert region["segments"] == [{"start": 40, "end": 49}]
    assert region["covered_fraction"] == 0.25
    assert region["quality_issues"] == ["limited_reference_block_depth", "low_block_minimum_depth"]


@pytest.mark.parametrize("agi_format", ["vcf", "gvcf", "bam", "cram", "fastq", "genome"])
def test_variant_and_derived_call_quality_require_site_evidence(tmp_path, agi_format):
    # BAM, CRAM and FASTQ callsets enter the AGI builder as derived VCF records.
    reader = _build(tmp_path, [
        "1 10 . A G . PASS . GT:DP:GQ 0/1:8:45",
        "1 20 . A G . PASS . GT:DP:GQ 0/1:.:40",
        "1 30 . A G . PASS . GT:DP:GQ 0/1:22:0",
        "1 40 . A G . PASS . GT:DP:GQ 0/1:22:.",
        "1 50 . A G . LowQual . GT:DP:GQ 0/1:9:43",
        "1 60 . A G . PASS . GT:DP:GQ:FT 0/1:29:43:FAIL",
        "1 70 . A G . PASS . GT:DP:GQ 0/1:10:20",
        "1 80 . A G . FAIL . GT:DP:GQ ./.:8:0",
        "1 90 . A . . PASS END=99 GT:DP:GQ:MIN_DP 0/0:30:0:20",
    ], header="##source=Sequencing.com", agi_format=agi_format)
    calls = reader.classify_site_calls([("1", pos) for pos in range(10, 101, 10)])
    assert [r["state"] for r in calls[:8]] == ["low_quality_call"] * 6 + ["called", "no_call"]
    assert [r["issue"] for r in calls[:6]] == [
        "low_depth", "missing_depth", "low_genotype_quality", "missing_genotype_quality", "filtered", "filtered"
    ]
    if agi_format in {"vcf", "gvcf"}:
        assert calls[8]["state"] == "called"
    else:
        assert calls[8]["issue"] == "low_genotype_quality"
    assert calls[9]["state"] == "no_record"


def test_failed_or_incomplete_blocks_cannot_supply_limited_reference_evidence(tmp_path):
    reader = _build(tmp_path, [
        "1 10 . A <NON_REF> . FAIL END=19 GT:DP:GQ:MIN_DP 0/0:30:40:9",
        "1 20 . A <NON_REF> . PASS END=29 GT:DP:GQ:MIN_DP:FT 0/0:30:40:8:FAIL",
        "1 30 . A <NON_REF> . PASS END=39 GT:DP:GQ:MIN_DP 0/0:30:40:.",
        "1 40 . A <NON_REF> . PASS END=49 GT:DP:GQ:MIN_DP 0/0:30:0:8",
        "1 50 . A <NON_REF> . PASS END=59 GT:DP:GQ:MIN_DP 0/0:30:.:9",
        "1 60 . A <NON_REF> . PASS END=69 GT:DP:GQ:MIN_DP 0/0:8:40:20",
    ], header="##source=GATK", agi_format="gvcf")
    calls = reader.classify_site_calls([("1", pos) for pos in range(15, 66, 10)])
    assert [r["issue"] for r in calls] == [
        "filtered", "filtered", "missing_depth", "low_genotype_quality", "missing_genotype_quality", "low_depth"
    ]


@pytest.mark.parametrize("agi_format", sorted(SUPPORTED_CONSUMER_ARRAY_FORMATS))
def test_consumer_array_quality_is_limited_to_assayed_positions(tmp_path, monkeypatch, agi_format):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    cases = ActiveGenomeIndexContractFixtureMixin()._source_cases()
    writer = next(writer for case, fmt, writer in cases if fmt == agi_format and case.endswith("_zip"))
    parsed = parse_source(writer(tmp_path / "source"), genome_build="GRCh37")
    reader = open_reader(parsed["outputs"]["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE)
    calls = reader.classify_site_calls([("1", 100), ("1", 101), ("1", 300)])
    assert [r["state"] for r in calls] == ["called", "no_record", "called"]
    assert [r["record_kind"] for r in (calls[0], calls[2])] == ["array_call", "array_call"]
