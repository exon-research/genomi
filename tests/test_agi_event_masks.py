"""Synthetic combined-source interval masks at every reference inference boundary."""

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    connect,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.genotype_qc import assess_region_callability_from_agi
from genomi.capabilities.rare_variants.assessability import allele_reasons


@pytest.fixture
def reader(tmp_path):
    vcf = tmp_path / "sample.g.vcf"
    rows = [
        "chr1 10 . A <NON_REF> . PASS END=99 GT:DP:GQ 0/0:30:90",
        "chr1 100 . AT A . PASS . GT:DP:GQ 0/1:30:90",
        "chr1 110 . A C . PASS . GT:DP:GQ 0/1:30:90",
        "chr1 120 . A T . FAIL . GT:DP:GQ ./.:2:0",
    ]
    vcf.write_text(
        "##fileformat=VCFv4.3\n##reference=GRCh38\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
        + "".join(row.replace(" ", "\t") + "\n" for row in rows)
    )
    path = tmp_path / "index.sqlite"
    create_active_genome_index(vcf, path)
    with connect(path) as conn:
        conn.execute("create table agi_masks(chrom text, pos int, end int, reason text)")
        conn.executemany("insert into agi_masks values(?,?,?,?)", [
            ("1", 20, 40, "overlapping_variant"), ("1", 30, 50, "overlapping_variant"),
            ("1", 35, 35, "conflicting_calls"), ("1", 100, 101, "overlapping_variant"),
            ("1", 110, 120, "conflicting_calls"),
        ])
    return open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)


def test_masked_reference_and_clipped_region_qc(reader):
    sites = [("chr1", pos) for pos in (19, 20, 35, 50, 51, 100, 110, 120)]
    assert [row["state"] for row in reader.classify_site_calls(sites)] == [
        "called", "overlapping_variant", "conflicting_calls", "overlapping_variant",
        "called", "called", "conflicting_calls", "no_call",
    ]
    spans = [("1", 18, 19), ("1", 18, 20), ("1", 18, 50), ("1", 119, 120)]
    assert [row["state"] for row in reader.classify_reference_intervals(spans)] == [
        "called", "overlapping_variant", "conflicting_calls", "no_call",
    ]
    segments = [{"start": 19, "end": 19}, {"start": 51, "end": 51}]
    assert reader.coverage("1", 19, 51)["segments"] == segments
    qc = assess_region_callability_from_agi(reader.agi_path, "1:19-51")
    assert qc["segments"] == segments
    assert qc["quality_issues"] == ["conflicting_calls", "overlapping_variant"]
    assert not qc["can_support_negative_or_reference_claim"]


def test_dense_panel_preserves_aliases_gaps_masks_and_input_order(reader):
    intervals = [("1", 18, 19), ("chr1", 35, 38), ("MT", 12, 13), ("1", 119, 120), ("2", 3, 90)]
    sites = [span[:2] for span in intervals]
    single_calls = [reader.classify_site_calls([site])[0] for site in sites]
    single_spans = [reader.classify_reference_intervals([span])[0] for span in intervals]
    assert reader.classify_site_calls(sites * 8) == single_calls * 8
    assert reader.classify_reference_intervals(intervals * 8) == single_spans * 8


def test_dense_dosage_preserves_mask_and_bounds_when_all_contigs_are_absent(reader):
    with connect(reader.agi_path) as conn:
        conn.execute("insert into agi_masks values('2', 17, 17, 'conflicting_calls')")
    panel = [
        dict(variant_index=i, chrom="chr2", pos=pos, effect_allele="C", other_allele="A", effect_weight=1)
        for i, pos in enumerate((17, 18, 0, 17))
    ]
    rows = reader.dosage_for_variants(panel)
    assert [(row["variant_index"], row["reason"]) for row in rows] == [
        (0, "conflicting_calls"), (1, "no_record_at_locus"), (2, "invalid_coordinate"), (3, "conflicting_calls"),
    ]


def test_allow_exact_deletion_without_inferring_other_alleles(reader):
    deletion = reader.resolve_locus_genotype("1", 100, "AT", "A")
    assert deletion["support_status"] == "supported"
    for pos, alt, reason in [
        (20, "T", "overlapping_variant"),
        (35, "T", "conflicting_calls"),
        (100, "C", "overlapping_variant"),
        (110, "C", "conflicting_calls"),
    ]:
        support = reader.resolve_locus_genotype("1", pos, "A", alt)
        assert support["support_status"] == "unknown"
        assert support["site_observation"]["site_status"] == reason
        assert support["accepted_report_evidence_classes"] == []
    assert reader.resolve_locus_genotype("1", 120, "A", "T")["support_status"] == "no_call"
    other = ("1", 100, "A", "C")
    partial = ("1", 19, "AC", "A")
    assert allele_reasons(reader, {other, partial}, {}, reader.callset_scope(), "GRCh38", "GRCh38") == {
        other: "overlapping_variant", partial: "overlapping_variant",
    }


def test_panel_dosage_never_converts_a_masked_reference_to_zero(reader):
    panel = [
        dict(variant_index=pos, chrom="1", pos=pos, reference_allele=ref,
             effect_allele=alt, other_allele=ref, effect_weight=1.0)
        for pos, ref, alt in [(20, "A", "C"), (100, "AT", "A"), (110, "A", "C"), (120, "A", "T")]
    ]
    overlap, deletion, conflict, no_call = reader.dosage_for_variants(panel)
    assert overlap["reason"] == "overlapping_variant"
    assert deletion["effect_allele_dosage"] == 1
    assert conflict["reason"] == "conflicting_calls"
    assert no_call["reason"] == "no_call"


def test_array_probe_in_mixed_index_does_not_narrow_sequence_scope(reader):
    with connect(reader.agi_path) as conn:
        conn.execute("update records set record_kind='array_call' where pos=110")
    assert reader.callset_scope() == "variant_sites_and_reference_blocks"
    with connect(reader.agi_path) as conn:
        conn.execute("delete from records where record_kind='reference_block'")
    assert reader.callset_scope() == "variant_sites_only"
