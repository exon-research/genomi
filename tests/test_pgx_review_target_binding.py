"""Trace a PharmCAT finding through the research store and medication review."""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from genomi.capabilities.pharmacogenomics import clinpgx, pgxdb
from genomi.interfaces.presentation import present_result
from genomi.operations import OperationError, call_operation
from tests.support.capabilities.pgx_review import PGxMedicationReviewTestBase


class MedicationReviewTargetBindingTests(PGxMedicationReviewTestBase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.public = self.enterContext(patch.object(clinpgx, "lookup_clinpgx", return_value={}))
        self.enterContext(patch.object(pgxdb, "lookup_pgxdb", return_value={}))
        source = self.root / "synthetic.vcf"
        source.write_text(
            "##fileformat=VCFv4.2\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            "1\t12345\trs12345\tA\tG\t.\tPASS\t.\tGT\t0/1\n",
            encoding="utf-8",
        )
        call_operation("genomi.parse_source", {"source": str(source), "genome_build": "GRCh38"})

    def _import(self, *genes):
        calls = [{"gene": gene, "label": f"*1/*{i}"} for i, gene in enumerate(genes, 1)]
        annotation = {"drugRecommendation": "Synthetic guidance", "genotypes": [{"diplotypes": calls}]}
        drug = {"guidelines": [{"annotations": [annotation]}]}
        path = self.root / "synthetic.report.json"
        path.write_text(json.dumps({"drugs": {"source": {"examplemed": drug}}}), encoding="utf-8")
        imported = call_operation("genomi.invoke", {
            "tool": "pharmacogenomics.import_pharmcat_artifacts",
            "params": {"report_json": str(path)},
        })
        finding, = imported["record_research_payloads"]
        self.assertEqual(finding["scope"], "private")
        return finding

    def _review(self, **params):
        return call_operation("genomi.invoke", {
            "tool": "pharmacogenomics.review_medication",
            "params": {"drug": "examplemed", "include_active_genome_index": True, **params},
        })

    def test_scoped_recommendation_round_trip_keeps_the_sample_and_source_separate(self):
        note = self._import("ALPHA")
        with self.assertRaises(OperationError):
            call_operation("research.record", {"payload": note})
        stored = call_operation("research.record", {"scope": "private", "payload": note})
        self.assertEqual(stored["shared_sync"]["status"], "private_not_synced")
        for scope, genes in (("shared", []), ("private", ["ALPHA"])):
            queried = call_operation("research.query", {"scope": scope, "target_type": "drug", "drug": "examplemed"})
            self.assertEqual([item["target"]["gene"] for item in queried["records"]], genes)

        review = self._review(gene="alpha")
        row, = review["medication_review_matrix"]["rows"]
        self.assertEqual(row["gene"], "ALPHA")
        self.assertEqual(row["source_evidence_ids"], [])
        self.assertEqual(row["sample_evidence_ids"], row["stored_research_evidence_ids"])
        self.assertEqual(row["readiness"], "cannot_answer_yet")
        self.assertEqual(review["answer_support"]["status"], "sample_evidence_present")
        self.assertEqual(review["answer_support"]["stored_sample_pgx_summaries"][0]["gene"], "ALPHA")
        self.assertEqual(review["evidence_matrix"]["items"][0]["source"]["artifact"], note["source"]["artifact"])

    def test_gene_membership_is_exact_and_a_joint_recommendation_stays_joint(self):
        note = self._import("ALPHA", "BETA")
        call_operation("research.record", {"scope": "private", "payload": note})
        for gene, supported in (("ALPHA", True), ("BETA", True), ("BET", False), ("GAMMA", False)):
            with self.subTest(gene=gene):
                self.public.return_value = {
                    "summary": {"guideline_annotation_count": 1},
                    "guideline_annotations": [{"related_genes": [{"symbol": gene}], "summary": "Public guidance"}],
                }
                review = self._review(gene=gene)
                matrix = present_result("genomi.invoke", review)["medication_review_matrix"]
                self.assertEqual(review["sample_evidence"]["stored_sample_evidence_count"], int(supported))
                public, = [r for r in matrix["rows"] if r.get("source_evidence_ids")]
                self.assertEqual(public["gene"], gene)
                if supported:
                    sample, = [r for r in matrix["rows"] if r.get("stored_research_evidence_ids")]
                    self.assertEqual(sample["gene"], "ALPHA,BETA")
                    self.assertEqual(public["sample_evidence_ids"], sample["stored_research_evidence_ids"])
                    self.assertEqual(public["sample_relevance"]["state"], "sample_marker_observed")
                else:
                    self.assertEqual(matrix["row_count"], 1)
                    self.assertEqual(review["answer_support"]["status"], "public_source_evidence_present")
                    self.assertEqual(review["interpretation_readiness"]["personal_statement_support"], "needs_more_evidence")

    def test_unbound_private_note_does_not_supply_a_gene_to_a_drug_only_guideline(self):
        note = self._import("ALPHA")
        target = {"type": "drug", "drug": "examplemed"}
        call_operation("research.record", {"scope": "private", "payload": {**note, "target": target}})
        guideline = {
            "target": target,
            "source": {"title": "Public", "type": "guideline", "url": "https://example.invalid/guideline"},
            "finding": {"type": "clinpgx_guideline_annotation", "text": "Medication context"},
        }
        call_operation("research.record", {"scope": "shared", "payload": guideline})
        review = self._review(gene="ALPHA", rsid="rs12345")
        self.assertEqual(review["sample_evidence"]["stored_sample_evidence_count"], 0)
        self.assertEqual(review["public_evidence"]["stored_source_evidence_count"], 1)
        public, = [r for r in review["medication_review_matrix"]["rows"] if r["source_evidence_ids"]]
        self.assertEqual(public["drug"], "examplemed")
        self.assertIsNone(public["gene"])
        self.assertIsNone(public["rsid"])
        self.assertEqual(public["sample_evidence_ids"], [])
        self.assertEqual(public["readiness"], "scoped_answer_only")

    def test_gene_binding_preserves_distinct_records_and_applies_before_limit(self):
        note = self._import("ALPHA")
        records = [
            {
                **note,
                "target": {**note["target"], "gene": gene},
                "finding": {"type": note["finding"]["type"], "text": "Same recommendation"},
                "source": {**note["source"], "accessed_at": f"2024-01-{day:02d}"},
            }
            for day, gene in enumerate(("ALPHA", "BETA", "GAMMA", "DELTA"), 1)
        ]
        stored = call_operation("research.record", {"scope": "private", "payload": records})
        self.assertEqual(stored["inserted_findings"], 4)
        review = self._review(gene="ALPHA", limit=1)
        row, = review["medication_review_matrix"]["rows"]
        self.assertEqual(row["gene"], "ALPHA")
        self.assertEqual(review["public_evidence"]["stored_research"]["status"], "completed")
