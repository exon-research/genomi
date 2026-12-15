"""Synthetic calls at public GRCh38 coordinates and provider header conventions."""

import gzip
import zipfile

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    append_reference_pass,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.genotype_qc import assess_region_callability_from_agi, assess_sample_qc_from_agi
from genomi.active_genome_index.source_intake import detect_source
from genomi.capabilities.health_markers.operations import scan_markers


def build(tmp_path, header, rows, *, deferred=False, agi_format=None):
    vcf = tmp_path / "anonymous.vcf"
    vcf.write_text(
        f"##fileformat=VCFv4.3\n##reference=GRCh38\n{header}\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
        + "".join(row.replace(" ", "\t") + "\n" for row in rows)
    )
    detection = detect_source(vcf)
    path = tmp_path / "test.sqlite"
    create_active_genome_index(
        vcf, path, source_format=agi_format or detection.source_format,
        provider=detection.provider, defer_reference=deferred,
    )
    if deferred:
        append_reference_pass(path)
    return detection, open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)


@pytest.mark.parametrize(("header", "alt", "deferred"), [
    ("##source=Sequencing.com (30x WGS)\n##source=GvcfReblocker", ".", False),
    ("##DRAGENCommandLine=<ID=dragen>\n##dataAnalysisProvider=Sequencing.com", "<NON_REF>", True),
    ("##source=Sequencing.com", "<*>", False),
])
def test_provider_reference_evidence_reaches_all_read_paths(tmp_path, header, alt, deferred):
    detection, reader = build(tmp_path, header, [
        f"19 44908600 . A {alt} . PASS END=44908900 GT:DP:GQ:MIN_DP 0/0:33:0:24",
    ], deferred=deferred)
    assert detection.provider == "sequencingdotcom"
    sites = [("19", 44908600), ("19", 44908684), ("19", 44908822)]
    assert [row["state"] for row in reader.classify_site_calls(sites)] == ["called"] * 3
    assert reader.classify_site_calls(sites, min_depth=25)[0]["state"] == "low_quality_call"
    point = reader.resolve_locus_genotype("19", 44908600, "A", "G")
    assert point["sample_observation"]["reference_call_supported"]
    region = assess_region_callability_from_agi(reader.agi_path, "19:44908600-44908900")
    assert region["covered_fraction"] == 1
    report = scan_markers(reader, genome_build="GRCh38", domain_ids=["alzheimer_disease_apoe"])
    assert report["haplotype_calls"][0]["diplotype"] == "ε3/ε3"
    for call in report["marker_calls"]:
        assert call["call_state"] == "genotype_observed"
        assert call["call_quality"] == {
            "filter": "PASS", "depth": 24, "genotype_quality": 0,
            "reference_quality_basis": "sequencingdotcom_pass_min_dp",
        }


@pytest.mark.parametrize(("header", "provider"), [
    ("##source=GvcfReblocker", None),
    ("##source=Sequencing.company", None),
    ("##comment=##source=Sequencing.com", None),
    ("##DRAGENCommandLine=<ID=dragen>", "dantelabs"),
    ("##source=MegaBOLT_scheduler", "nebula"),
    ("##source=GATK", None),
])
def test_other_providers_use_standard_gq(tmp_path, header, provider):
    detected, reader = build(tmp_path, header, [
        "1 10 . A <NON_REF> . PASS END=20 GT:DP:GQ:MIN_DP 0/0:28:0:22",
        "1 21 . A <NON_REF> . PASS END=30 GT:DP:GQ:MIN_DP 0/0:28:35:22",
    ])
    assert detected.provider == provider
    assert [x["state"] for x in reader.classify_site_calls([("1", 15), ("1", 25)])] == [
        "low_quality_call", "called",
    ]
    assert reader.resolve_locus_genotype("1", 10, "A", "C")["support_status"] == "weak"


@pytest.mark.parametrize("agi_format", ["bam", "cram", "fastq", "genome"])
def test_derived_calls_keep_their_own_quality_semantics(tmp_path, agi_format):
    _, reader = build(tmp_path, "##source=Sequencing.com", [
        "1 10 . A . . PASS END=20 GT:DP:GQ:MIN_DP 0/0:28:0:22",
    ], agi_format=agi_format)
    assert reader.classify_site_calls([("1", 14)])[0]["state"] == "low_quality_call"


def test_only_passing_hom_reference_blocks_with_positive_minimum_are_eligible(tmp_path):
    _, reader = build(tmp_path, "##source=Sequencing.com", [
        "1 10 . A . . PASS END=19 GT:DP:GQ:MIN_DP 0/0:30:0:9",
        "1 20 . A . . PASS END=29 GT:DP:GQ 0/0:30:0",
        "1 30 . A . . PASS END=39 GT:DP:GQ:MIN_DP 0/0:30:0:.",
        "1 40 . A . . PASS END=49 GT:DP:GQ:MIN_DP:FT 0/0:30:0:25:LowQual",
        "1 50 . A . . LowQual END=59 GT:DP:GQ:MIN_DP 0/0:30:0:21",
        "1 60 . A . . . END=69 GT:DP:GQ:MIN_DP 0/0:30:0:21",
        "1 70 . A G . PASS . GT:DP:GQ:MIN_DP 0/0:30:0:21",
        "1 80 . A G . PASS . GT:DP:GQ:MIN_DP 0/1:30:0:21",
        "1 90 . A . . PASS END=99 GT:DP:GQ:MIN_DP ./.:30:0:21",
        "1 100 . A . . PASS END=109 GT:DP:GQ:MIN_DP 0/0:30:0:0",
        "1 110 . A . . PASS END=119 GT:DP:GQ:MIN_DP 0/0:30:.:25",
        "1 120 . A . . PASS END=129 GT:DP:GQ:MIN_DP 0:30:0:21",
    ])
    calls = reader.classify_site_calls([("1", pos) for pos in range(10, 121, 10)])
    assert [x["state"] for x in calls] == ["low_quality_call"] * 8 + ["no_call", "low_quality_call", "low_quality_call", "called"]
    assert reader.resolve_locus_genotype("1", 80, "A", "G")["support_status"] == "weak"


def test_panel_dosage_requires_block_evidence_for_the_provider(tmp_path):
    _, reader = build(tmp_path, "##source=Sequencing.com", [
        "1 100 . A . . PASS END=110 GT:DP:GQ 0/0:30:0",
        "1 111 . A . . PASS END=120 GT:DP:GQ:MIN_DP 0/0:30:0:19",
    ])
    panel = [
        dict(variant_index=i, chrom="1", pos=pos, reference_allele="A",
             effect_allele="A", other_allele="G", effect_weight=1)
        for i, pos in enumerate([100, 105, 111, 115])
    ]
    calls = reader.dosage_for_variants(panel)
    assert [x["status"] for x in calls] == ["missing", "missing", "matched", "matched"]
    assert calls[3]["effect_allele_dosage"] == 2


def test_qc_separates_block_placeholders_from_low_quality_variants(tmp_path):
    _, reader = build(tmp_path, "##source=Sequencing.com", [
        "1 100 . A . . PASS END=110 GT:DP:GQ:MIN_DP 0/0:30:0:19",
        "1 111 . A G . PASS . GT:DP:GQ 0/1:30:0",
        "1 112 . A G . PASS . GT:DP:GQ 0/1:30:35",
    ])
    qc = assess_sample_qc_from_agi(reader.agi_path, evidence_db=tmp_path / "evidence.sqlite")
    assert qc["summary"]["genotype_quality_present_records"] == 3
    assert qc["summary"]["low_genotype_quality_records"] == 1
    assert qc["summary"]["block_minimum_records"] == 1


def test_sample_filter_blocks_curated_reference_inference(tmp_path):
    _, reader = build(tmp_path, "##source=Sequencing.com", [
        "19 44908600 . A . . PASS END=44908900 GT:DP:GQ:MIN_DP:FT 0/0:32:0:21:LowQual",
    ])
    report = scan_markers(reader, genome_build="GRCh38", domain_ids=["alzheimer_disease_apoe"])
    assert [row["call_state"] for row in report["marker_calls"]] == ["low_quality_genotype"] * 2


def test_archive_detection_uses_payload_header(tmp_path):
    archive = tmp_path / "unknown.zip"
    raw = (
        "##fileformat=VCFv4.2\n##source=Sequencing.com (30x WGS)\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
        "1\t100\t.\tA\t.\t.\tPASS\tEND=110\tGT:DP:GQ:MIN_DP\t0/0:30:0:21\n"
    )
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("anonymous.vcf.gz", gzip.compress(raw.encode()))
    detected = detect_source(archive)
    assert detected.provider == "sequencingdotcom"
    assert detected.member_name == "anonymous.vcf.gz"
