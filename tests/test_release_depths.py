"""Allele-level read evidence, including release changes that also changed review."""

from genomi.active_genome_index.vcf import sample_metrics
from tests import test_evidence_updates as fx
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


class ReleaseDepthTests(McpTrajectoryMixin, fx.EvidenceUpdateTestCase):
    def test_depth_fallback_requires_a_complete_vector(self):
        for value in ("20,.", "6,-1", "1", "1,2,3", "x,7", "2147483648,0"):
            with self.subTest(value=value):
                self.assertEqual(sample_metrics("GT:AD", "0/1:" + value, allele_count=2), ("0/1", None, None))
        self.assertEqual(sample_metrics("GT:AD:DP", "0/1:20,.:13", allele_count=2), ("0/1", 13, None))

    def test_presented_depths_are_target_specific(self):
        self.install_earlier_release()
        source = self.genomi_home / "depths.vcf"
        lines = fx.GENOME.read_text().splitlines()
        for i, line in enumerate(lines):
            if line.startswith("1\t1000\t"):
                lines[i] = "1\t1000\t.\tA\tC,G\t99\tPASS\t.\tGT:DP:GQ:AD:ADALL\t2/1:80:42:10,8,2:5,1,4"
            if line.startswith("1\t2000\t"):
                lines[i] = "1\t2000\t.\tC\tT\t99\tPASS\t.\tGT:DP:GQ:AD:ADALL\t1/1:.:40:35,.:0,0"
        source.write_text("\n".join(lines) + "\n")
        self.parse(source)
        self.tool(fx.RECORD)
        self.install_later_release()
        rows = {r["pos"]: r for r in self.tool(fx.COMPARE)["reclassified"]}
        first = rows[1000]
        self.assertTrue(first["review_status_also_changed"])
        self.assertEqual(first["alt_allele_count"], 1)
        self.assertEqual(
            first["allele_depths"],
            {
                "AD": {"target": 2, "total": 20, "fraction": 0.1},
                "ADALL": {"target": 4, "total": 10, "fraction": 0.4},
                "AD_minus_ADALL_fraction": -0.3,
            },
        )
        self.assertEqual(rows[2000]["support_status"], "unknown")
        self.assertEqual(
            rows[2000]["allele_depths"],
            {
                "AD": {"state": "invalid_allele_depths"},
                "ADALL": {"state": "zero_total_depth"},
            },
        )
