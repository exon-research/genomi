"""An indexed observation can retain its provenance without establishing a genotype."""

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.record_queries import query_records
from genomi.active_genome_index.site_join import join_sites
from genomi.active_genome_index.site_table import SiteTable
from genomi.evidence import query_genotype_support
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


SUPPORT = "active_genome_index.classify_genotype_support"
OUTSIDE = "out_of_scope_for_input"


def write_vcf(path, *rows, header="##reference=GRCh38"):
    path.write_text(
        f"##fileformat=VCFv4.3\n{header}\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
        + "".join(row.replace(" ", "\t") + "\n" for row in rows)
    )
    return path


def assert_excluded(row, reason):
    assert row["coverage_state"] == OUTSIDE
    assert row["reason"] == reason
    assert row["support_status"] == "unknown"
    assert row["accepted_report_evidence_classes"] == []
    observation = row["sample_observation"]
    assert observation["site_status"] == reason
    assert observation["alt_allele_count"] is None
    assert not observation["reference_call_supported"]
    assert not observation["target_alt_observed"]


def score(chrom, pos, ref="A"):
    return dict(
        chrom=chrom, pos=pos, reference_allele=ref, effect_allele="G",
        other_allele=ref, variant_index=pos, effect_weight=1,
    )


@pytest.mark.parametrize("header,build,chrom,alias,end,reason", [
    ("##reference=GRCh38", "auto", "chrM", "MT", 16569, "outside_assembly_contig"),
    ("##reference=GRCh37", "auto", "MT", "chrMT", 16569, "outside_assembly_contig"),
    ("##reference=GRCh38", "auto", "chr1", "1", 248956422, "outside_assembly_contig"),
    ("##contig=<ID=MT,length=16571>", "GRCh37", "chrM", "M", 16571, "outside_declared_contig"),
    ("##contig=<ID=M,length=16571>", "GRCh38", "chrMT", "chrM", 16569, "outside_assembly_contig"),
    ("##contig=<ID=chrUn_a,length=25>", "auto", "Un_a", "chrUn_a", 25, "outside_declared_contig"),
])
def test_reader_applies_bounds_to_each_target(tmp_path, header, build, chrom, alias, end, reason):
    path = tmp_path / "agi.sqlite"
    create_active_genome_index(write_vcf(
        tmp_path / "calls.vcf",
        f"{chrom} {end} . A G . PASS . GT:DP:GQ 1:23:60",
        f"{chrom} {end + 1} . A G . PASS . GT:DP:GQ 1:23:60",
        header=header,
    ), path, genome_build=build)
    reader = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)
    sites = [(alias, end + 1), (chrom, end), (alias, end + 1)]
    with reader.locus_genotypes() as resolver:
        valid = resolver.resolve_locus_genotype(alias, end, "A", "G")
        assert valid["support_status"] == "supported"
        assert valid["sample_observation"]["alt_allele_count"] == 1
        invalid = resolver.resolve_locus_genotype(alias, end + 1, "A", "G")
        assert_excluded(invalid, reason)
        assert invalid["matched_records"][0]["chrom"] == chrom
        assert_excluded(resolver.resolve_locus_genotype(alias, end, "AC", "A"), reason)
    calls = reader.classify_site_calls(sites)
    assert calls[0] == calls[2] == {"state": OUTSIDE, "reason": reason}
    assert calls[1]["state"] == "called"
    doses = reader.dosage_for_variants([score(*site) for site in sites] + [score(alias, end, "AC")])
    assert [row["status"] for row in doses] == ["excluded", "matched", "excluded", "excluded"]
    assert doses[0]["reason"] == doses[-1]["reason"] == reason
    assert doses[1]["effect_allele_dosage"] == 1


@pytest.mark.parametrize("row,pos,reason", [
    ("1 19 . AAA GGG . PASS . GT:DP:GQ 1:23:60", 20, "outside_declared_contig"),
    ("1 20 . AC A . PASS . GT:DP:GQ 0:23:60", 20, "outside_declared_contig"),
    ("1 19 . A <NON_REF> . PASS END=21 GT:DP:GQ 0:23:60", 19, "outside_declared_contig"),
    ("1 19 . A <NON_REF> . PASS END=21 GT:DP:GQ 0:23:60", 20, "outside_declared_contig"),
    ("1 0 . A <NON_REF> . PASS END=2 GT:DP:GQ 0:23:60", 1, "invalid_coordinate"),
    ("1 0 . A G . PASS . GT:DP:GQ 1:23:60", 0, "invalid_coordinate"),
])
def test_overhanging_observation_cannot_establish_a_genotype_or_coverage(tmp_path, row, pos, reason):
    path = tmp_path / "agi.sqlite"
    create_active_genome_index(
        write_vcf(tmp_path / "calls.vcf", row, header="##contig=<ID=chr1,length=20>"), path,
    )
    reader = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)
    call = reader.resolve_locus_genotype("1", pos, "A", "G")
    assert_excluded(call, reason)
    assert len(call["matched_records"]) == 1
    expected = {"state": OUTSIDE, "reason": reason}
    assert reader.classify_site_calls([("1", pos)]) == [expected]
    if pos > 0:
        observations = query_records(reader, [f"1:{pos}"], None)
        assert observations["coverage_state"] == OUTSIDE
        region, = observations["regions"]
        assert region["reason"] == reason
        record, = region["records"]
        assert record["allele_counts"] is None
        assert record["reason"] == reason
        assert reader.classify_reference_intervals([("1", pos, pos)]) == [expected]
    coverage = reader.coverage("1", pos, pos)
    assert coverage["coverage_state"] == OUTSIDE
    assert coverage["covered_bases"] is None
    assert len(coverage["records"]) == 1
    (dose,) = reader.dosage_for_variants([score("1", pos)])
    assert dose["status"] == "excluded"
    assert dose["reason"] == reason
    assert dose["record"]["genotype"] == call["matched_records"][0]["genotype"]


def test_only_reference_bases_consume_space_and_unknown_assembly_has_no_implied_limit(tmp_path):
    path = tmp_path / "agi.sqlite"
    create_active_genome_index(write_vcf(
        tmp_path / "calls.vcf",
        "1 20 . A AG . PASS . GT:DP:GQ 1:23:60",
        "chrM 16570 . A G . PASS . GT:DP:GQ 1:23:60",
        header="##contig=<ID=1,length=20>",
    ), path)
    reader = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)
    assert reader.resolve_locus_genotype("chr1", 20, "A", "AG")["support_status"] == "supported"
    assert reader.resolve_locus_genotype("MT", 16570, "A", "G")["support_status"] == "supported"
    known = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE, genome_build="hg38")
    assert_excluded(known.resolve_locus_genotype("MT", 16570, "A", "G"), "outside_assembly_contig")
    assert known.classify_reference_intervals([("1", 19, 21)]) == [
        {"state": OUTSIDE, "reason": "outside_declared_contig"}
    ]


def test_secondary_anchor_inside_a_multibase_call_must_also_fit(tmp_path):
    path = tmp_path / "agi.sqlite"
    create_active_genome_index(write_vcf(
        tmp_path / "calls.vcf",
        "chr1 19 . AA GG . PASS . GT:DP:GQ 1:23:60",
        "chr1 20 . AC GC . PASS . GT:DP:GQ 1:23:60",
        header="##contig=<ID=1,length=20>",
    ), path)
    reader = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)
    assert_excluded(reader.resolve_locus_genotype("1", 19, "AA", "GG"), "outside_declared_contig")
    assert reader.classify_site_calls([("1", 19)]) == [
        {"state": OUTSIDE, "reason": "outside_declared_contig"}
    ]


class EvidenceBoundsTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        path = write_vcf(
            self.genomi_home / "sample.vcf",
            "chrM 16569 . A G . PASS . GT:DP:GQ 1:23:60",
            "chrM 16570 rs32 A G . PASS . GT:DP:GQ 1:23:60",
            "chrM 16571 rs33 A G . PASS . GT:DP:GQ 0:23:60",
            "chr1 248956421 . A <NON_REF> . PASS END=248956423 GT:DP:GQ 0/0:27:70",
        )
        self.tool("genomi.parse_source", source=str(path), auto_reference_fasta=False)

    def test_mixed_panel_and_individual_evidence_keep_scope_and_raw_observations(self):
        db = self.genomi_home / "support.sqlite"
        good, alt, ref, empty = [
            dict(chrom="MT", pos=pos, ref="A", alt="G") for pos in range(16569, 16573)
        ]
        panel = self.tool(SUPPORT, alleles=[alt, good, ref, alt], db=str(db))
        first, valid, third, duplicate = panel["results"]
        assert first == duplicate
        assert valid["support_status"] == "supported"
        assert panel["evidence_envelope"]["observations"]["support_counts"] == {"supported": 1, "unknown": 3}
        for row, target, gt in [(first, alt, "1"), (third, ref, "0")]:
            assert_excluded(row, "outside_assembly_contig")
            assert row["matched_records"][0]["genotype"] == gt
            assert row["matched_records"][0]["chrom"] == "chrM"
            stored = query_genotype_support(db, **target)["latest"]
            assert stored["support_status"] == "unknown"
            assert stored["sample_observation"]["site_status"] == "outside_assembly_contig"
            same = self.tool(SUPPORT, **target)
            assert_excluded(same, "outside_assembly_contig")
            assert same["agi_snapshot_id"] == panel["agi_snapshot_id"]
            assert same["evidence_envelope"]["finding_state"] == "not_assessed"
        entirely_outside = self.tool(SUPPORT, alleles=[ref, empty])
        assert entirely_outside["coverage_state"] == OUTSIDE
        assert entirely_outside["evidence_envelope"]["finding_state"] == "not_assessed"
        assert not entirely_outside["evidence_envelope"]["negative_inference"]["allowed"]
        assert_excluded(entirely_outside["results"][1], "outside_assembly_contig")

    def test_reference_blocks_past_the_end_cannot_support_absence(self):
        for region in ("1:248956421", "1:248956422-248956423", "MT:16571"):
            result = self.tool("active_genome_index.classify_region_callability", region=region)
            assert result["coverage_state"] == OUTSIDE
            assert result["reason"] == "outside_assembly_contig"
            assert not result["can_support_negative_or_reference_claim"]
            assert result["accepted_report_evidence_classes"] == []
            assert result["evidence_envelope"]["finding_state"] == "not_assessed"


@pytest.mark.parametrize("hint", [None, "hg38", "auto"])
@pytest.mark.parametrize("by_import", [False, True])
def test_queries_and_joins_use_the_retained_assembly(tmp_path, hint, by_import):
    class Rows:
        def __init__(self):
            self.count = 0

        def write(self, entry):
            self.count += 1
            self.entry = entry

        def receipt(self):
            return {}

    vcf = write_vcf(
        tmp_path / "calls.vcf", "chrM 16570 . A G . PASS . GT 1",
        header="##source=local" if by_import else "##reference=GRCh38",
    )
    path = tmp_path / "agi.sqlite"
    create_active_genome_index(vcf, path, genome_build="GRCh38" if by_import else "auto")
    reader = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE, genome_build=hint)
    mask = tmp_path / "track.bed"
    mask.write_text("##reference=GRCh38\nMT\t16569\t16570\n")
    table = tmp_path / "sites.tsv"
    table.write_text("chrom\tpos\tref\talt\nMT\t16570\tA\tG\n")
    writer = Rows()
    raw = query_records(reader, ["MT:16570"], mask)
    joined = join_sites(reader, SiteTable(table, "GRCh38", None), writer, mask_path=mask, overlaps_only=True)
    for result, group in ((raw, raw["regions"][0]), (joined, writer.entry)):
        assert result["coverage_state"] == group["coverage_state"] == OUTSIDE
        assert result["mask"]["genome_build"] == "GRCh38"
        assert group["records"][0]["allele_counts"] is None
        assert group["reason"] == "outside_assembly_contig"
    assert writer.entry["records"][0]["allele_links"][0]["copies"] is None
    mask.write_text("##reference=GRCh37\nMT\t16569\t16570\n")
    with pytest.raises(ValueError, match="genome build"):
        query_records(reader, ["MT:16570"], mask)


def test_sample_qc_retains_import_build_without_a_header_claim(tmp_path):
    from genomi.active_genome_index.genotype_qc import assess_sample_qc_from_agi

    path = tmp_path / "agi.sqlite"
    vcf = write_vcf(tmp_path / "input.vcf", "1 99 . A G . PASS . GT 1", header="##source=local")
    create_active_genome_index(vcf, path, genome_build="GRCh37")
    qc = assess_sample_qc_from_agi(path, evidence_db=tmp_path / "qc.sqlite")
    assert qc["genome_build"] == "GRCh37"
    with pytest.raises(ValueError, match="genome build"):
        assess_sample_qc_from_agi(path, genome_build="GRCh38")


def test_unrepresentable_user_coordinates_are_handled_before_binding(tmp_path):
    from genomi.active_genome_index.genotype_qc import assess_region_callability_from_agi

    path = tmp_path / "agi.sqlite"
    create_active_genome_index(write_vcf(tmp_path / "input.vcf", "1 99 . A G . PASS . GT 1"), path)
    reader = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)
    pos = 2**63
    assert reader.classify_site_calls([("1", pos)])[0]["state"] == OUTSIDE
    with pytest.raises(ValueError, match="index integer range"):
        reader.resolve_locus_genotype("1", pos, "A", "G")
    with pytest.raises(ValueError, match="index integer range"):
        reader.coverage("1", pos, pos)
    with pytest.raises(ValueError, match="index integer range"):
        assess_region_callability_from_agi(path, "1:" + str(pos))
