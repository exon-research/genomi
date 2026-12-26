"""Join presented ClinVar matches to individual observations in the same index."""

import gzip
import json

from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_multi_intake import vcf


class ClinVarObservationLinks(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        library.parent.mkdir(parents=True)
        with gzip.open(library, "wt") as handle:
            handle.write(
                "##fileformat=VCFv4.2\n##fileDate=20260312\n##source=ClinVar\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
                "1\t100\t111\tA\tG\t.\t.\tALLELEID=12;CLNSIG=Benign\n"
                "1\t100\t112\tA\tG\t.\t.\tALLELEID=12;CLNSIG=Uncertain_significance\n"
            )

    def _parse(self, name, *depths):
        source = vcf(
            self.genomi_home / name,
            "1 100 . A G . LowQual . GT:DP:GQ:AD 0/1:30:40:15,15",
            *(
                f"1 100 . A G . PASS NOTE=PRIVATE_INFO GT:DP:GQ:AD 0/1:30:40:{ad}"
                for ad in depths
            ),
            "1 100 . A G . PASS . GT:DP:GQ:AD 0/0:30:40:30,0",
            sample="PRIVATE_SAMPLE",
        )
        self.tool(
            "genomi.parse_source",
            source=source["path"],
            genome_build="GRCh38",
            auto_reference_fasta=False,
        )
        return self.tool("active_genome_index.query_records", regions=["1:100"])

    def test_filtered_matches_link_to_distinct_depths_and_keep_the_locus_conflict(self):
        observations = self._parse("first.vcf", "10,20", "17,13")
        records = {
            row["record_offset"]: row for row in observations["regions"][0]["records"]
        }
        for selection, expected in (
            ({}, ["111", "112"]),
            ({"variation_ids": ["112"]}, ["112"]),
        ):
            matches = self.tool("clinvar.query_matches", **selection)
            self.assertEqual(
                matches["agi_snapshot_id"], observations["agi_snapshot_id"]
            )
            linked = []
            for row in matches["match_records"]:
                self.assertEqual(row["locus_issue"], "conflicting_genotypes")
                call = row["sample_call"]
                record = records[call["record_offset"]]
                linked.append((row["clinvar"]["clinvar_id"], record["sample"]["AD"]))
            self.assertCountEqual(
                linked, [(vid, ad) for vid in expected for ad in ("10,20", "17,13")]
            )
            rendered = json.dumps(matches)
            private = (
                "PRIVATE_INFO",
                "PRIVATE_SAMPLE",
                str(self.genomi_home),
                "10,20",
                "17,13",
            )
            self.assertFalse(any(value in rendered for value in private))

    def test_repeated_records_do_not_multiply_support_in_candidate_groups(self):
        self._parse("repeats.vcf", "10,20", "10,20")
        matches = self.tool("clinvar.query_matches", variation_ids=["111"])
        offsets = {
            row["sample_call"]["record_offset"] for row in matches["match_records"]
        }
        self.assertEqual(len(offsets), 2)
        inventory = self.tool(
            "clinvar.scan_candidates", evidence_groups=["clinvar_vus"]
        )
        (group,) = inventory["candidates_by_evidence_group"]
        (candidate,) = group["candidates"]
        self.assertEqual(candidate["sample_call_state"], "discordant")
        self.assertEqual(candidate["genotype_support"], "unknown")
        self.assertEqual(len(candidate["sample_calls"]), 1)

    def test_equal_offsets_from_different_snapshots_cannot_be_joined_alone(self):
        first = self._parse("first.vcf", "10,20")
        second = self._parse("second.vcf", "20,10")
        self.assertNotEqual(first["agi_snapshot_id"], second["agi_snapshot_id"])
        offsets = []
        for observations in (first, second):
            result = self.tool(
                "clinvar.query_matches",
                agi_id=observations["agi_id"],
                variation_ids=["111"],
            )
            self.assertEqual(result["agi_snapshot_id"], observations["agi_snapshot_id"])
            (match,) = result["match_records"]
            offsets.append(match["sample_call"]["record_offset"])
        self.assertEqual(offsets[0], offsets[1])
