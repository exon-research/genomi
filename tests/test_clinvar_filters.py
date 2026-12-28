"""Site FILTER and sample FT in synthetic ClinVar evidence."""

import gzip
import json
import os
from unittest.mock import patch

from genomi import GenomeTables
from genomi.capabilities.health_markers.review import _reconcile_call
from genomi.evidence import (
    build_clinvar_annotation_index,
    extract_clinvar_candidates,
    import_clinvar_vcf,
    match_clinvar_variants,
)
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


ELIGIBLE = {
    101: ("PASS", "PASS"),
    102: ("PASS", "."),
    103: (".", "PASS"),
    104: (".", "."),
    105: ("PASS", None),  # no FT key
    106: ("PASS", ""),  # trailing value omitted
}
FAILED = {107: ("PASS", "LowGQ"), 108: ("LowQual", "PASS"), 109: ("LowQual", "LowGQ")}
ACCEPTED = {"FILTER": [".", "PASS"], "FORMAT/FT": [".", "PASS", "", None]}


def _filters(rows):
    return {r["pos"]: (r["filter"], r.get("genotype_filter")) for r in rows}


def _candidates(result):
    (group,) = result["candidates_by_evidence_group"]
    return group["candidates"]


class ClinVarFilters(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.source = self.genomi_home / "sample.vcf"
        self.release = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        self.release.parent.mkdir(parents=True)
        header = "##fileformat=VCFv4.2\n##reference=GRCh38\n"
        columns = "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO"
        with gzip.open(self.release, "wt") as library, self.source.open("w") as sample:
            library.write(header + "##source=ClinVar\n##fileDate=20260301\n" + columns + "\n")
            sample.write(header + columns + "\tFORMAT\tSAMPLE\n")
            for pos, (site, ft) in (ELIGIBLE | FAILED).items():
                library.write(f"1\t{pos}\t{pos}\tA\tG\t.\t.\tCLNSIG=Uncertain_significance\n")
                fmt = "GT:DP:GQ" if ft is None else "GT:DP:GQ:FT"
                call = "0/1:45:90" + (f":{ft}" if ft else "")
                sample.write(f"1\t{pos}\t.\tA\tG\t60\t{site}\t.\t{fmt}\t{call}\n")

    def parse(self):
        self.tool("genomi.parse_source", source=str(self.source), genome_build="GRCh38", auto_reference_fasta=False)

    def test_matching_and_python_joins_distinguish_absent_empty_and_unfiltered(self):
        self.parse()
        for status in ("completed", "cached"):
            match = self.tool("clinvar.match_variants")
            self.assertEqual(match["status"], status)
            self.assertEqual(match["stats"]["skipped_non_pass_records"], len(FAILED))
            self.assertEqual(match["evidence_envelope"]["coverage"]["accepted_filters"], ACCEPTED)
        query = self.tool("clinvar.query_matches")
        self.assertEqual(_filters(r["sample_call"] for r in query["match_records"]), ELIGIBLE)
        failed = self.tool("clinvar.query_matches", variation_ids=list(map(str, FAILED)))
        coverage = failed["evidence_envelope"]["coverage"]
        self.assertEqual(failed["coverage_state"], "in_scope_empty")
        self.assertTrue(coverage["pass_only"])
        self.assertEqual(coverage["accepted_filters"], ACCEPTED)
        self.assertEqual(coverage["skipped_non_pass_records"], len(FAILED))
        with GenomeTables() as genome:
            table = genome.query_matches()
            self.assertEqual(list(table), query["match_records"])
            calls = genome.match_calls(table, fields=["FT"])
            self.assertEqual({r["pos"]: (r["filter"], r["format_FT"]) for r in calls}, ELIGIBLE)

    def test_compact_candidates_replay_and_health_review_keep_the_original_filters(self):
        self.parse()
        self.tool(
            "active_genome_index.classify_genotype_support",
            alleles=[{"chrom": "1", "pos": pos, "ref": "A", "alt": "G"} for pos in ELIGIBLE],
        )
        output = self.genomi_home / "inventory.json"
        self.tool("clinvar.scan_candidates", output=str(output))
        inventory = json.loads(output.read_text())["candidate_inventory"]
        self.assertEqual(_filters(item["variant"] for item in inventory), ELIGIBLE)
        self.assertEqual(
            {r["variant"]["pos"] for r in inventory if "quality_or_low_call_support_context" in r["buckets"]},
            {102, 103, 104},
        )
        with patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1", GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS="30"):
            scan = self.tool("genomi.invoke", tool="clinvar.scan_candidates", params={}, view="compact")
        trace = scan["full_trace"]
        replay = self.tool(trace["operation"], **trace["params"])["operation_result"]
        for result in (scan, replay):
            self.assertEqual(result["evidence_envelope"]["coverage"]["accepted_filters"], ACCEPTED)
        table = _candidates(scan)
        rows = [dict(zip(table["columns"], r, strict=True)) for r in table["rows"]]
        self.assertEqual(rows, _candidates(replay))
        self.assertEqual(rows, _candidates(self.tool("health_markers.review_genome")["clinvar"]))
        self.assertEqual(
            {r["variant"]: (r["filter"], r["genotype_filter"]) for r in rows},
            {f"1-{pos}-A-G": filters for pos, filters in ELIGIBLE.items()},
        )

    def test_independent_marker_conflict_withholds_both_filters_with_the_call(self):
        self.parse()
        row = next(r for r in _candidates(self.tool("clinvar.scan_candidates")) if r["variant"] == "1-101-A-G")
        self.assertEqual(row["genotype_filter"], "PASS")
        conflict = _reconcile_call(row, {"1:101": ["A/G", "G/G"]})
        self.assertEqual(conflict["genotype_support"], "unknown")
        self.assertEqual(conflict["conflicting_genotypes"], ["A/G", "G/G"])
        self.assertEqual([conflict.get(key) for key in ("genotype", "filter", "genotype_filter")], [None] * 3)

    def test_unrestricted_python_inventory_keeps_failed_sample_filters_and_site_status(self):
        db = self.genomi_home / "evidence.sqlite"
        import_clinvar_vcf(self.release, db, source_version="20260301", genome_build="GRCh38")
        matches = self.genomi_home / "matches.jsonl"
        for passing, expected in ((True, ELIGIBLE), (False, ELIGIBLE | FAILED)):
            match_clinvar_variants(self.source, db, matches, pass_only=passing)
            calls = (json.loads(line)["sample_variant"] for line in matches.read_text().splitlines())
            self.assertEqual(_filters(calls), expected)
            index = build_clinvar_annotation_index(matches)
            self.assertEqual(_filters(item["variant"] for item in index["annotations"]), expected)
            scan = extract_clinvar_candidates(matches)
            self.assertEqual(scan["evidence_envelope"]["coverage"]["pass_only"], passing)
            self.assertEqual(_filters(item["variant"] for item in scan["candidate_inventory"]), expected)
            self.assertEqual(
                {r["variant"]: (r["filter"], r["genotype_filter"]) for r in _candidates(scan)},
                {f"1-{pos}-A-G": filters for pos, filters in expected.items()},
            )
