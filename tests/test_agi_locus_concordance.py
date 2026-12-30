"""Cross-check per-allele support and bulk site calls on synthetic VCFs."""

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)


@pytest.fixture(params=[False, True], ids=["forward", "reversed"])
def read_calls(request, tmp_path):
    def build(*rows):
        vcf = tmp_path / "calls.vcf"
        vcf.write_text(
            "##fileformat=VCFv4.3\n##reference=GRCh38\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            + "".join(
                f"1\t{pos}\t.\t{ref}\t{alt}\t.\tPASS\t.\tGT:DP:GQ:PS\t{sample}\n"
                for pos, ref, alt, sample in (reversed(rows) if request.param else rows)
            )
        )
        index = tmp_path / "agi.sqlite"
        create_active_genome_index(vcf, index)
        return open_reader(index, need=ActiveGenomeIndexNeed.REFERENCE)

    return build


def assert_conflict(support):
    assert support["support_status"] == "unknown"
    assert support["accepted_report_evidence_classes"] == []
    assert support["sample_observation"]["alt_allele_count"] is None
    site = support["site_observation"]
    assert site["site_status"] == "conflicting_genotypes"
    assert site["allele_bases"] == []
    assert site["reference_call_supported"] is False
    assert len(site["observed_genotypes"]) >= 2


def score(effect, other):
    return dict(chrom="1", pos=100, effect_allele=effect, other_allele=other,
                variant_index=0, effect_weight=1)


def test_partial_call_blocks_copy_counts_on_split_rows(read_calls):
    reader = read_calls((100, "A", "C", "0|1:30:80:7"), (100, "A", "G", "1|.:30:80:7"))
    for alt in "GC":
        support = reader.resolve_locus_genotype("1", 100, "A", alt)
        assert support["support_status"] == "no_call"
        observation = support["sample_observation"]
        assert observation["genotype"] == "1|."
        assert observation["alt_allele_count"] is None
        assert observation["reference_call_supported"] is False
        assert len(support["matched_records"]) == 2
        (dose,) = reader.dosage_for_variants([score(alt, "A")])
        assert (dose["status"], dose["reason"]) == ("missing", "no_call")
    assert reader.classify_site_calls([("1", 100)])[0]["state"] == "no_call"


@pytest.mark.parametrize("extra", [(), ((100, "A", "G", "0|0:30:80:7"),)])
def test_zero_copies_of_another_split_alt_preserve_the_target(read_calls, extra):
    reader = read_calls((100, "A", "C", "0|1:30:80:7"), *extra)
    support = reader.resolve_locus_genotype("1", 100, "A", "C")
    assert support["support_status"] == "supported"
    assert support["sample_observation"]["alt_allele_count"] == 1
    for dose in reader.dosage_for_variants([score("C", "A"), score("A", "C")]):
        assert dose["status"] == "matched"
        assert dose["record"]["alt"] == "C"
        assert dose["effect_allele_dosage"] == 1


def test_split_calls_require_a_score_model_covering_both_carried_alleles(read_calls):
    reader = read_calls((100, "A", "C", "0|1:30:80:7"), (100, "A", "G", "1|0:30:80:7"))
    pair, ref, outside = reader.dosage_for_variants([score("C", "G"), score("A", ""), score("C", "A")])
    assert pair["effect_allele_dosage"] == 1
    assert pair["record"]["genotype"] == "0|1"
    assert pair["record"]["additional_call_records"][0]["genotype"] == "1|0"
    assert ref["effect_allele_dosage"] == 0
    assert (outside["status"], outside["reason"]) == ("missing", "genotype_allele_outside_score_alleles")


@pytest.mark.parametrize("gt,ploidy", [("0|0", 2), ("0/0", 2), ("0", 1)])
def test_split_reference_calls_count_only_declared_effects_without_other_allele(read_calls, gt, ploidy):
    reader = read_calls(*[(100, "A", alt, f"{gt}:30:80:7") for alt in "CG"])
    omitted = score("C", "")
    del omitted["other_allele"]
    c, g, unknown, paired, outside, mismatch = reader.dosage_for_variants([
        omitted, dict(score("G", ""), reference_allele="A"), score("T", ""),
        score("C", "A"), score("C", "G"), dict(omitted, reference_allele="T"),
    ])
    for alt, dose in zip("CG", [c, g], strict=True):
        point = reader.resolve_locus_genotype("1", 100, "A", alt)
        assert point["sample_observation"]["alt_allele_count"] == 0
        assert dose["status"] == "matched"
        assert dose["effect_allele_dosage"] == dose["contribution"] == 0
        assert dose["ploidy"] == ploidy
        assert dose["record"]["alt"] == alt
        assert dose["record"]["genotype"] == gt
    assert (unknown["status"], unknown["reason"]) == ("missing", "effect_allele_not_in_record")
    assert paired["effect_allele_dosage"] == 0
    assert paired["match_type"].startswith("reference_")
    assert paired["record"]["alt"] == "C"
    reverse, absent = reader.dosage_for_variants([score("A", "G"), score("A", "T")])
    assert reverse["effect_allele_dosage"] == ploidy
    assert reverse["record"]["alt"] == "G"
    assert (absent["status"], absent["reason"]) == ("missing", "other_allele_not_in_record")
    assert outside["status"] == "missing"
    assert mismatch["reason"] == "reference_mismatch"


@pytest.mark.parametrize("ref,sample,reason", [
    ("A", "0|.:30:80:7", "no_call"),
    ("A", "0|0:0:80:7", "zero_depth_reference_block"),
    ("A", "0|0:30:0:7", "unconfirmed_reference_block"),
    ("A", "0:30:80:7", "conflicting_genotype_calls"),
    ("T", "0|0:30:80:7", "conflicting_genotype_calls"),
])
def test_split_reference_calls_cannot_override_an_unusable_sibling(read_calls, ref, sample, reason):
    reader = read_calls((100, "A", "C", "0|0:30:80:7"), (100, ref, "G", sample))
    dose, = reader.dosage_for_variants([score("C", "")])
    assert dose["reason"] == reason
    assert "effect_allele_dosage" not in dose


@pytest.mark.parametrize("rows", [
    [("C", "1/1"), ("G", "0/1")],
    [("C", "0/1"), ("G", "0/1"), ("T", "0/1")],
    [("C", "1"), ("G", "0/1")],
    [("C,G", "0/1"), ("G", "0/1")],
    [("C", "1|0"), ("G", "1|0")],
    [("C", "1|0"), ("C", "0|1")],
    [("C", "0/1"), ("<NON_REF>", "0/0")],
])
def test_conflicts_apply_to_every_target(read_calls, rows):
    reader = read_calls(*[(100, "A", alt, f"{gt}:30:80:7") for alt, gt in rows])
    assert reader.classify_site_calls([("1", 100)]) == [{"state": "conflicting_calls"}]
    for alt in "CGT":
        assert_conflict(reader.resolve_locus_genotype("1", 100, "A", alt))
    (dose,) = reader.dosage_for_variants([score("C", "A")])
    assert (dose["status"], dose.get("reason")) == ("excluded", "conflicting_genotype_calls")


@pytest.mark.parametrize("left,right", [
    ("1/0:30:80:.", "0/1:30:80:."),
    ("1|0:30:80:7", "0|1:30:80:7"),
    ("1|0:30:80:7", "1|0:30:80:8"),
])
def test_distinct_split_alts_share_the_available_copies(read_calls, left, right):
    reader = read_calls((100, "A", "C", left), (100, "A", "G", right), (100, "A", "C", left))
    assert reader.classify_site_calls([("1", 100)])[0]["state"] == "called"
    for alt in "CG":
        support = reader.resolve_locus_genotype("1", 100, "A", alt)
        assert support["support_status"] == "supported"
        site = support["site_observation"]
        assert site["alt_allele_count"] == 1
        assert sorted(site["allele_bases"]) == ["C", "G"]
        assert site["source_record"]["alt"] == alt


def test_unsplit_and_split_rows_are_consistent(read_calls):
    reader = read_calls((100, "A", "C,G", "2/1:25:70:."), (100, "A", "G", "1/0:40:60:."))
    assert reader.classify_site_calls([("1", 100)])[0]["state"] == "called"
    for alt in "CG":
        support = reader.resolve_locus_genotype("1", 100, "A", alt)
        assert support["support_status"] == "supported"
        assert support["sample_observation"]["alt_allele_count"] == 1


def test_concordant_duplicates_choose_quality_then_stable_gt(read_calls):
    reader = read_calls(
        (100, "A", "C", "1/0:25:70:."), (100, "A", "C", "0/1:25:70:."),
        (100, "A", "C", "0/1:100:2:."),
    )
    obs = reader.resolve_locus_genotype("1", 100, "A", "C")["sample_observation"]
    assert (obs["depth"], obs["observed_genotype"], obs["alt_allele_count"]) == (25, "A/C", 1)


@pytest.mark.parametrize("alt,gt", [("TA", "1/1"), ("GT", "0/1"), ("GC", "0/1")])
def test_all_overlapping_projections_must_agree(read_calls, alt, gt):
    reader = read_calls((98, "TGA", "TGC", "0/1:80:60:."), (99, "GA", alt, f"{gt}:25:70:."))
    support = reader.resolve_locus_genotype("1", 100, "A", "C")
    if alt == "GC":
        assert support["support_status"] == "supported"
        assert support["sample_observation"]["alt_allele_count"] == 1
    else:
        assert_conflict(support)


def test_weak_high_depth_projection_cannot_hide_a_supported_duplicate(read_calls):
    reader = read_calls((98, "TGA", "TGC", "0/1:80:2:."), (99, "GA", "GC", "1/0:25:70:."))
    support = reader.resolve_locus_genotype("1", 100, "A", "C")
    assert support["support_status"] == "supported"
    assert support["sample_observation"]["depth"] == 25


def test_unprojectable_overlap_cannot_establish_a_target_call(read_calls):
    reader = read_calls((98, "TGA", "TGC", "0/1:80:60:."), (99, "GA", "GAT", "0/1:25:70:."))
    support = reader.resolve_locus_genotype("1", 100, "A", "C")
    assert support["support_status"] == "unknown"
    assert support["site_observation"]["site_status"] == "complex_projection_unresolved"
    assert support["sample_observation"]["alt_allele_count"] is None
    assert support["accepted_report_evidence_classes"] == []


def test_site_call_cannot_assess_an_unlisted_insertion(read_calls):
    reader = read_calls((100, "A", "C", "0/1:30:70:."))
    support = reader.resolve_locus_genotype("1", 100, "A", "AT")
    assert support["support_status"] == "unknown"
    assert support["sample_observation"]["alt_allele_count"] is None
    assert support["site_observation"]["reference_call_supported"] is False


def test_an_insertion_preserves_raw_gt_without_assessing_a_different_snv(read_calls):
    reader = read_calls((100, "A", "AT", "0/1:30:70:."))
    support = reader.resolve_locus_genotype("1", 100, "A", "C")
    assert support["support_status"] == "unknown"
    assert support["sample_observation"]["alt_allele_count"] is None
    assert support["site_observation"]["allele_bases"] == ["A", "AT"]
    assert support["site_observation"]["reference_call_supported"] is False


def test_unmeasured_incompatible_genotypes_cannot_supply_copy_counts(read_calls):
    reader = read_calls((100, "A", "C", "1/1:.:.:."), (100, "A", "G", "0/1:.:.:."))
    assert_conflict(reader.resolve_locus_genotype("1", 100, "A", "C"))


def test_projected_phase_requires_consistent_positions_in_a_shared_set(read_calls):
    reader = read_calls((98, "TGA", "TGC", "0|1:80:60:7"), (99, "GA", "GC", "1|0:25:70:7"))
    assert_conflict(reader.resolve_locus_genotype("1", 100, "A", "C"))


@pytest.mark.parametrize("other", ["1/1:30:80:.", "0/1:30:80:."])
def test_missing_quality_does_not_hide_conflicting_alt_copies(read_calls, other):
    reader = read_calls((100, "A", "C", "1/1:30:.:."), (100, "A", "G", other))
    assert reader.classify_site_calls([("1", 100)]) == [{"state": "conflicting_calls"}]
    for alt in "CG":
        assert_conflict(reader.resolve_locus_genotype("1", 100, "A", alt))


@pytest.mark.parametrize("other", ["0/1:30:.:.", "0/1:30:3:.", "0/1:2:80:."])
def test_only_measured_eligible_rows_can_contribute_to_a_merged_call(read_calls, other):
    reader = read_calls((100, "A", "C", "0/1:30:80:."), (100, "A", "G", other))
    target = reader.resolve_locus_genotype("1", 100, "A", "C")
    assert target["support_status"] == "supported"
    assert target["site_observation"]["allele_bases"] == ["A", "C"]
    assert target["site_observation"]["alt_allele_count"] == 1
    weak = reader.resolve_locus_genotype("1", 100, "A", "G")
    assert weak["support_status"] in {"weak", "unknown"}
    assert weak["site_observation"]["allele_bases"] == ["A", "G"]
    assert weak["accepted_report_evidence_classes"] == []


@pytest.mark.parametrize("inner,gt", [
    ("G", "0/0"), ("A", "1/1"), ("G", "1/1"), ("G", "0|1"),
])
def test_projected_substitution_checks_explicit_anchor_calls(read_calls, inner, gt):
    reader = read_calls((100, "ATC", "AGC", "1|0:24:44:28"), (101, "T", inner, f"{gt}:25:70:28"))
    assert_conflict(reader.resolve_locus_genotype("1", 101, "T", "G"))


def test_zero_copy_neighbor_does_not_conflict_with_an_independent_base(read_calls):
    reader = read_calls((100, "ATC", "AGC", "0/1:24:44:28"), (101, "T", "G", "0/0:25:70:28"))
    other = reader.resolve_locus_genotype("1", 102, "C", "A")
    assert other["sample_observation"]["alt_allele_count"] == 0


@pytest.mark.parametrize("first,second", [
    (("GCA", "ACA"), ("GC", "AC")),
    (("GC", "AC"), ("G", "A")),
    (("GCT", "GT"), ("GC", "G")),
    (("GCT", "GACT"), ("G", "GA")),
])
def test_compatibly_padded_aliases_do_not_rewrite_called_copies(read_calls, first, second):
    reader = read_calls((100, *first, "0/1:30:70:."), (100, *second, "1/0:20:70:."))
    assert reader.classify_site_calls([("1", 100)])[0]["state"] == "called"
    for ref, alt in (first, second):
        support = reader.resolve_locus_genotype("1", 100, ref, alt)
        assert support["support_status"] == "supported"
        assert sorted(support["sample_observation"]["allele_bases"]) == sorted([ref, alt])
        assert support["sample_observation"]["alt_allele_count"] == 1


@pytest.mark.parametrize("ref,alt,gt", [
    ("G", "A", "0/0"), ("G", "A", "1/1"), ("G", "A", "1|0"),
    ("GC", "TC", "0/1"), ("GT", "AT", "0/1"), ("T", "A", "0/1"),
])
def test_different_references_never_repair_a_contradiction(read_calls, ref, alt, gt):
    reader = read_calls((100, "GCA", "ACA", "0|1:30:70:7"), (100, ref, alt, f"{gt}:20:70:7"))
    assert reader.classify_site_calls([("1", 100)])[0]["state"] == "conflicting_calls"
    assert_conflict(reader.resolve_locus_genotype("1", 100, "GCA", "ACA"))


def test_padded_mnv_cannot_bypass_a_disagreement_at_its_second_base(read_calls):
    reader = read_calls(
        (140, "GTC", "AAC", "0/1:31:68:82"),
        (140, "GTCC", "AACC", "0/1:31:68:82"),
        (141, "T", "A", "0/0:31:68:82"),
    )
    for ref, alt in [("GTC", "AAC"), ("GTCC", "AACC")]:
        assert_conflict(reader.resolve_locus_genotype("1", 140, ref, alt))
    assert reader.classify_site_calls([("1", 140)])[0]["state"] == "conflicting_calls"


@pytest.mark.parametrize("phase,expected", [
    (("0|1", "1|0"), "supported"),
    (("1|0", "0|1"), "unknown"),
])
def test_split_inner_rows_are_compared_as_a_genotype(read_calls, phase, expected):
    reader = read_calls(
        (140, "GTC", "GAC,GGC", "1|2:31:68:82"),
        (141, "T", "G", f"{phase[0]}:31:68:82"),
        (141, "T", "A", f"{phase[1]}:31:68:82"),
    )
    for pos, ref, alt in [(140, "GTC", "GAC"), (141, "T", "G"), (141, "T", "A")]:
        result = reader.resolve_locus_genotype("1", pos, ref, alt)
        if expected == "supported":
            assert result["support_status"] == expected
            assert result["sample_observation"]["alt_allele_count"] == 1
        else:
            assert_conflict(result)
    expected_site = "called" if expected == "supported" else "conflicting_calls"
    assert [r["state"] for r in reader.classify_site_calls([("1", 140), ("1", 141)])] == [expected_site] * 2


def test_matching_overlapping_substitutions_do_not_duplicate_support(read_calls):
    reader = read_calls((100, "GTCC", "GAGC", "0/1:31:68:82"), (101, "TC", "AG", "1/0:30:69:."))
    for pos, ref, alt in [(100, "GTCC", "GAGC"), (101, "TC", "AG")]:
        result = reader.resolve_locus_genotype("1", pos, ref, alt)
        assert result["support_status"] == "supported"
        assert result["sample_observation"]["alt_allele_count"] == 1


def test_concordant_single_bases_do_not_hide_disagreement_about_whole_alleles(read_calls):
    # Both bases are heterozygous in each record, but only one GT carries AG.
    reader = read_calls((100, "GTCC", "GAGC", "0/1:31:68:82"), (101, "TC", "AC,TG", "1/2:30:69:."))
    for pos, ref, alt in [(100, "GTCC", "GAGC"), (101, "TC", "AC")]:
        assert_conflict(reader.resolve_locus_genotype("1", pos, ref, alt))


@pytest.mark.parametrize("gt", ["0/1", "1/1"])
@pytest.mark.parametrize("phase", [("/", "/"), ("|", "|")])
def test_merge_distinct_raw_alts_before_slicing_to_the_same_base(read_calls, gt, phase):
    reader = read_calls(
        (140, "GT", "AG", f"1{phase[0]}0:30:60:82"),
        (140, "GT", "GG", f"0{phase[1]}1:30:60:82"),
        (141, "T", "G", f"{gt}:30:60:82"),
    )
    result = reader.resolve_locus_genotype("1", 141, "T", "G")
    if gt == "1/1":
        assert result["support_status"] == "supported"
        assert result["sample_observation"]["alt_allele_count"] == 2
        expected = "called"
    else:
        assert_conflict(result)
        expected = "conflicting_calls"
    assert [r["state"] for r in reader.classify_site_calls([("1", 140), ("1", 141)])] == [expected] * 2


def test_copy_changing_only_an_outer_base_is_still_one_split_allele(read_calls):
    reader = read_calls((140, "GT", "AT", "1|0:30:60:82"), (140, "GT", "GG", "0|1:30:60:82"),
                        (141, "T", "A", "0|0:30:60:82"), (141, "T", "G", "0|1:30:60:82"))
    assert reader.resolve_locus_genotype("1", 141, "T", "G")["support_status"] == "supported"
    assert [r["state"] for r in reader.classify_site_calls([("1", 140), ("1", 141)])] == ["called"] * 2


@pytest.mark.parametrize("depth", [25, 90])
def test_projected_split_record_cannot_supply_its_own_partial_gt(read_calls, depth):
    reader = read_calls(
        (139, "AGTC", "AGGC,AGAC", "2|1:30:60:82"),
        (140, "GTC", "GGC", f"0|1:{depth}:60:82"),
        (140, "GTC", "GAC", "1|0:31:60:82"),
    )
    result = reader.resolve_locus_genotype("1", 141, "T", "G")
    assert result["support_status"] == "unknown"
    assert result["sample_observation"]["alt_allele_count"] is None
    assert result["accepted_report_evidence_classes"] == []


def test_multi_base_zero_copy_call_covers_its_literal_reference(read_calls):
    reader = read_calls(
        (140, "GTC", "GTG", "0/1:30:60:82"),
        (141, "TC", "TG", "0/0:30:60:82"),
    )
    assert_conflict(reader.resolve_locus_genotype("1", 140, "GTC", "GTG"))
    assert reader.classify_site_calls([("1", 140)])[0]["state"] == "conflicting_calls"
