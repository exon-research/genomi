"""A parsed PharmCAT artifact can describe an uncalled locus."""

import gzip
import json
import tempfile
import unittest
from pathlib import Path

from genomi.capabilities.pharmacogenomics.pharmcat import import_pharmcat_artifacts


class PharmCATResultTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, filename, data):
        path = self.root / filename
        path.write_text(json.dumps(data) if isinstance(data, dict) else data, encoding="utf-8")
        return path

    def test_missing_sites_are_distinct_across_genes_and_files_before_display_limits(self):
        results = [
            {
                "gene": f"G{i}",
                "chromosome": "chr1",
                "matchData": {
                    "missingPositions": [{"position": i + 1}, {"position": 1}],
                    "missingRequiredPositions": ["chr1:1"],
                    "missingAmp1Positions": [],
                },
            }
            for i in range(103)
        ]
        self.write("x.match.json", {"results": results})
        with gzip.open(self.root / "x.missing_pgx_positions.vcf.gz", "wt") as handle:
            handle.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n")
            for pos in range(50, 111):
                handle.write(f"1\t{pos}\t.\tA\tC\t.\t.\t.\n")
        result = import_pharmcat_artifacts(output_dir=self.root)
        matcher = result["artifacts"]["named_allele_match_json"]
        self.assertTrue(matcher["truncated"])
        self.assertEqual(matcher["missing_position_count"], 103)
        self.assertEqual(matcher["records"][1]["missing_position_count"], 2)
        self.assertEqual(matcher["records"][1]["missing_required_position_count"], 1)
        self.assertEqual(matcher["records"][1]["missing_amp_tier_one_position_count"], 0)
        self.assertEqual(result["artifacts"]["missing_position_overlap_count"], 54)
        ready = result["interpretation_readiness"]
        self.assertEqual(ready["missing_pgx_position_count"], 110)
        self.assertEqual(ready["missing_position_sources"], ["named_allele_match_json", "missing_pgx_positions"])
        self.assertEqual(ready["personal_statement_support"], "needs_more_evidence")
        self.assertEqual(result["sample_pgx_matrix"]["row_count"], 0)
        self.assertEqual(result["record_research_payloads"], [])

    def test_unknown_coverage_and_explicitly_empty_are_distinct(self):
        for data, expected in (
            ({}, None),
            ({"missingPositions": [{}]}, None),
            ({"missingPositions": "unknown"}, None),
            ({"missingPositions": [{"position": True}]}, None),
            ({"missingPositions": []}, 0),
            ({"missingPositions": [{"position": 100, "chromosome": "7"}]}, 1),
        ):
            with self.subTest(data=data):
                p = self.write("x.match.json", {"results": [{"gene": "G", "chromosome": "chr7", "matchData": data}]})
                result = import_pharmcat_artifacts(match_json=p)
                self.assertEqual(result["interpretation_readiness"]["missing_pgx_position_count"], expected)

    def test_only_supported_calls_flow_to_research_and_matrix(self):
        calls = self.write(
            "x.report.tsv",
            "Gene\tSource Diplotype\tPhenotype\tMissing positions\n"
            "A\tUnknown/Unknown\tNo Result\tyes\nB\t*1/*3\tn/a\tno\n",
        )
        matcher = self.write(
            "x.match.json",
            {
                "results": [
                    {"gene": "A", "diplotypes": [], "warnings": ["missing"]},
                    {"gene": "B", "diplotypes": [{"name": "*1/*3"}, {"name": "Unknown/Unknown"}]},
                ]
            },
        )
        unknown = {"label": "Unknown/Unknown", "phenotypes": ["No Result"], "matchScore": 0}
        phenotype = self.write(
            "x.phenotype.json",
            {
                "geneReports": {
                    "A": {"callSource": "MATCHER", "sourceDiplotypes": [unknown]},
                    "B": {"callSource": "MATCHER", "sourceDiplotypes": [unknown, {"label": "*1/*3"}]},
                    "C": {"callSource": "OUTSIDE", "sourceDiplotypes": [{"activityScore": 0}]},
                    "D": {"callSource": "NONE", "recommendationDiplotypes": [{"label": "*1/*1"}]},
                }
            },
        )
        result = import_pharmcat_artifacts(match_json=matcher, calls_only_tsv=calls, phenotype_json=phenotype)
        matrix = result["sample_pgx_matrix"]["rows"]
        self.assertEqual(sorted(r["gene"] for r in matrix), ["B", "B", "B", "C"])
        self.assertEqual(next(r["activity_score"] for r in matrix if r["gene"] == "C"), 0)
        self.assertEqual({r.get("diplotype") for r in matrix if r["gene"] == "B"}, {"*1/*3"})
        payloads = result["record_research_payloads"]
        self.assertEqual(sorted(p["target"]["gene"] for p in payloads), ["B", "B", "B", "C"])
        self.assertEqual(result["artifacts"]["named_allele_match_json"]["records"][0]["warning_count"], 1)
        self.assertIsNone(result["interpretation_readiness"]["missing_pgx_position_count"])

    def test_each_gene_keeps_its_own_diplotype_and_phenotype(self):
        first = {"gene": "ALPHA", "allele1": {"name": "*1"}, "allele2": {"name": "*1"}, "phenotypes": ["Z result"]}
        second = {"gene": "BETA", "allele1": {"name": "*3"}, "allele2": {"name": "*2"}, "phenotypes": ["A result"]}
        missing = {"gene": "OTHER", "label": "Unknown/Unknown", "phenotypes": ["No Result"]}
        annotations = [
            {"drugRecommendation": "review", "genotypes": [{"diplotypes": [first, second, missing]}]},
            {"drugRecommendation": "no data", "genotypes": [{"diplotypes": [missing]}]},
        ]
        path = self.write(
            "x.report.json", {"drugs": {"source": {"example": {"guidelines": [{"annotations": annotations}]}}}}
        )
        result = import_pharmcat_artifacts(report_json=path)
        targets = result["medication_review_targets"]["targets"]
        self.assertEqual(
            [(t["gene"], t["known_diplotype"], t["known_phenotype"]) for t in targets],
            [("ALPHA", "*1/*1", "Z result"), ("BETA", "*3/*2", "A result")],
        )
        self.assertEqual([p["target"]["gene"] for p in result["record_research_payloads"]], ["ALPHA,BETA"])
        self.assertEqual(result["artifacts"]["report_json"]["recommendations"]["record_count"], 2)

    def test_selects_one_exact_basename_or_returns_an_unresolved_selection(self):
        for name, label in (("source", "*1/*3"), ("source.rep", "*2/*2")):
            self.write(f"{name}.report.tsv", f"Gene\tSource Diplotype\nTEST\t{label}\n")
        for base, status, labels in (
            ("source", "completed", ["*1/*3"]),
            ("source.rep", "completed", ["*2/*2"]),
            ("absent", "no_pharmcat_artifacts", []),
            (None, "ambiguous_pharmcat_artifacts", []),
        ):
            with self.subTest(base=base):
                result = import_pharmcat_artifacts(output_dir=self.root, base_filename=base)
                self.assertEqual(result["status"], status)
                self.assertEqual([r["diplotype"] for r in result["sample_pgx_matrix"]["rows"]], labels)
                self.assertEqual(result["summary"]["record_count"], len(labels))
                self.assertEqual(result["summary"]["artifact_count"], len(labels))
        sub = self.root / "other"
        sub.mkdir()
        self.write("other/source.match.json", {"results": []})
        mixed = import_pharmcat_artifacts(output_dir=self.root, base_filename="source")
        self.assertEqual(mixed["status"], "ambiguous_pharmcat_artifacts")
        self.assertEqual(mixed["sample_pgx_matrix"]["row_count"], 0)

    def test_incompatible_report_metadata_blocks_evidence_even_for_explicit_files(self):
        for key, conflicting, status in (
            ("sampleId", "A", "conflicting_pharmcat_samples"),
            ("genomeBuild", "GRCh37", "conflicting_pharmcat_builds"),
        ):
            with self.subTest(key=key):
                metadata = {"sampleId": "B", "genomeBuild": "GRCh38"}
                match = self.write(
                    "m.json",
                    {
                        "metadata": metadata,
                        "results": [
                            {"gene": "TEST", "diplotypes": [{"name": "*1/*2"}]},
                        ],
                    },
                )
                report = self.write("r.json", {"matcherMetadata": {**metadata, key: conflicting}})
                result = import_pharmcat_artifacts(match_json=match, report_json=report)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["sample_pgx_matrix"]["row_count"], 0)
                self.assertEqual(result["record_research_payloads"], [])
                self.assertEqual(
                    result["interpretation_readiness"]["personal_statement_support"], "needs_more_evidence"
                )
