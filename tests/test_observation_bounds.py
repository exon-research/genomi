"""A genotype outside a contig remains auditable but supplies no dosage."""

import pytest

from genomi import Callsets, GenomeTables, project_haplotypes
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_callsets import indexed
from tests.test_multi_intake import vcf

OP = "active_genome_index.query_records"


class ObservationLimits(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def test_unusable_calls_remain_auditable_in_site_joins(self):
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        src = vcf(
            self.genomi_home / "invalid.vcf",
            "chrM 16569 . A G . PASS . GT 1",
            "chrM 16570 . A G . PASS . GT 1",
            "chrM 16571 . A G . PASS . GT 0",
            "chrUn_A 13 . A G . PASS . GT 0/1",
            build="GRCh38\n##contig=<ID=chrUn_A,length=12>",
        )
        self.tool(
            "genomi.parse_source",
            source=src["path"],
            genome_build="GRCh38",
            auto_reference_fasta=False,
        )
        sites = [
            {"chrom": c, "pos": p, "ref": "A", "alt": "G"}
            for c, p in [("MT", 16569), ("MT", 16570), ("MT", 16571), ("chrUn_A", 13)]
        ]
        regions = [f"{s['chrom']}:{s['pos']}" for s in sites]
        single = self.tool(OP, regions=regions[1:])
        self.assertEqual(single["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(single["record_overlaps"], 3)
        all_sites = self.tool(OP, regions=regions)
        self.assertEqual(all_sites["coverage_state"], "data_returned")
        with GenomeTables(workspace=self.genomi_home) as tables:
            outside = tables.join_sites(sites[1:], genome_build="GRCh38")
            self.assertEqual(outside.result["coverage_state"], "out_of_scope_for_input")
            joined = list(tables.join_sites(sites, genome_build="GRCh38"))
        self.assertEqual(joined[0]["records"][0]["allele_links"][0]["copies"], 1)
        self.assertEqual(joined[0]["records"][0]["allele_counts"], [0, 1])
        for entry, group, raw in zip(
            joined[1:], single["regions"], ["1", "0", "0/1"], strict=True
        ):
            self.assertEqual(entry["coverage_state"], "out_of_scope_for_input")
            (row,) = entry["records"]
            self.assertEqual(row["genotype"], raw)
            self.assertEqual(row["reason"], entry["reason"])
            self.assertIsNone(row["allele_counts"])
            self.assertIsNone(row["allele_links"][0]["copies"])
            self.assertIsNone(group["records"][0]["allele_counts"])


@pytest.mark.parametrize("csi", [False, True])
def test_overlong_records_and_valid_neighbors(tmp_path, csi):
    path = indexed(
        tmp_path,
        "p",
        [
            "chr1 248956421 good C T . PASS . GT 0/1",
            "chr1 248956422 over AA GA . PASS . GT 0/1",
        ],
        csi=csi,
    )
    with Callsets({"a": path}, genome_build="GRCh38") as source:
        good, over = source.query("1", 248956421, 248956422)["a"]["records"]
        assert good["allele_counts"] == [1, 1]
        assert over["allele_counts"] is None
        assert over["reason"] == "outside_assembly_contig"
        assert (
            source.query("1", 248956421, ref="C", alt="T")["a"]["records"][0][
                "allele_links"
            ][0]["copies"]
            == 1
        )
        target = {"chrom": "1", "pos": 248956422, "ref": "A", "alt": "G"}
        (call,) = source.base_calls([target])
        assert call["status"] == "outside_assembly_contig"
        assert call["alt_copies"] is call["ref_copies"] is None
        group = source.query("1", 248956422, ref="A", alt="G")["a"]
        assert group["coverage_state"] == "out_of_scope_for_input"
        assert group["records"][0]["allele_links"][0]["copies"] is None
        assert project_haplotypes(group, "A").reason == "outside_assembly_contig"
        result = list(source.iter_alleles("1", trim=True))
        assert [r["samples"]["a"]["records"][0]["copies"] for r in result] == [1, None]


def test_trimmed_target_past_end_does_not_certify_copy_count(tmp_path):
    path = indexed(tmp_path, "ok", ["1 248956422 ok A G . PASS . GT 0/1"])
    with Callsets({"a": path}, genome_build="GRCh38") as source:
        exact = source.query("1", 248956422, ref="A", alt="G")["a"]
        invalid = source.query("1", 248956422, ref="AC", alt="GC")["a"]
        assert exact["records"][0]["allele_links"][0]["copies"] == 1
        assert invalid["records"][0]["allele_counts"] == [1, 1]
        assert invalid["records"][0]["allele_links"][0]["copies"] is None
        assert invalid["reason"] == "outside_assembly_contig"
