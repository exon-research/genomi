"""Synthetic end-to-end checks for AVI build, scope, index and checkpoint handling."""

from __future__ import annotations

import gzip
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import pysam

from genomi.capabilities.variant.effect_prediction import personal_materialize
from genomi.operations import call_operation
from genomi.runtime.libraries import manager as library_manager
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.test_personal_effect_predictions import (
    MATCH_OP,
    QUERY_OP,
    _AVI_V1_ROWS,
    _MINI_GENCODE_GTF,
    _SAMPLE_VCF,
    _write_avi_file,
)


class AviMatchSafetyTests(GenomiRuntimeTestCase):
    def prepare(self, *, build: str = "GRCh38", csi: bool = False) -> None:
        root = Path(self._home_tmp.name)
        sample = root / "synthetic.vcf"
        text = _SAMPLE_VCF
        if build == "GRCh37":
            text = text.replace("248956422", "249250621").replace("83257441", "81195210")
        sample.write_text(text, encoding="utf-8")
        call_operation("genomi.parse_source", {"source": str(sample), "genome_build": build})

        scores = _write_avi_file(root / "avi.tsv", _AVI_V1_ROWS, tabix=not csi)
        if csi:
            scores = Path(pysam.tabix_index(str(scores), seq_col=0, start_col=1, end_col=1, csi=True))
        installed = library_manager.refresh(
            "alphagenome-avi-grch38", root=self.genomi_home, alphagenome_avi=str(scores)
        )
        self.assertEqual(installed["status"], "completed")

    def test_requested_build_must_agree_with_registered_genome(self) -> None:
        self.prepare(build="GRCh37")
        for params in ({}, {"genome_build": "GRCh38"}):
            with self.subTest(params=params):
                result = call_operation(MATCH_OP, params)
                self.assertEqual(result["status"], "out_of_scope_for_input")

    def test_csi_only_scores_match_exact_observed_alleles(self) -> None:
        self.prepare(csi=True)
        result = call_operation(MATCH_OP, {"parallel_workers": 1})
        self.assertEqual(result["coverage_audit"]["matched_snv_alleles"], 8)
        self.assertEqual(result["coverage_audit"]["reference_mismatch_alleles"], 1)
        query = call_operation(QUERY_OP, {"region": "chr1:1500-1500"})
        self.assertEqual([(row["alt"], row["prediction"]["phred"]) for row in query["variants"]], [("A", 22.0)])

    def test_partial_store_distinguishes_unmatched_chromosome_from_empty_region(self) -> None:
        self.prepare()
        gtf = self.genomi_home / "reference" / "gencode" / "gencode.v49.GRCh38.annotation.gtf.gz"
        gtf.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(gtf, "wt", encoding="utf-8") as handle:
            handle.write(_MINI_GENCODE_GTF)
        call_operation(MATCH_OP, {"chromosomes": ["1"]})
        for params in ({"chrom": "17"}, {"region": "chr17:10000-11000"}, {"genes": ["TESTGENE"]}):
            with self.subTest(params=params):
                result = call_operation(QUERY_OP, params)
                self.assertEqual(result["status"], "out_of_scope_for_input")
        empty = call_operation(QUERY_OP, {"region": "chr1:10000-11000"})
        self.assertEqual(empty["coverage_state"], "in_scope_empty")

    def test_resume_before_first_commit_starts_with_fresh_audit(self) -> None:
        self.prepare()
        params = {"parallel_workers": 1}
        baseline = call_operation(MATCH_OP, params)
        with (
            mock.patch.object(personal_materialize.avi_source, "match_chromosome_tabix", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            call_operation(MATCH_OP, {**params, "force": True})
        result = call_operation(MATCH_OP, params)
        self.assertEqual(result["coverage_audit"], baseline["coverage_audit"])

    def test_resume_counts_only_committed_chromosomes_after_interleaved_shards(self) -> None:
        self.prepare()

        def interrupted(futures):
            # Deliver the chr1:4000 mismatch first. Commit chr17 before the
            # other chr1 shard finishes, then simulate process interruption.
            ready = [(future.result(), future) for future in futures]
            yield from (future for (chrom, _, mismatches, _), future in ready if chrom == "chr1" and mismatches)
            yield from (future for (chrom, *_), future in ready if chrom == "chr17")
            raise InterruptedError("interrupted before chr1 commit")

        with (
            mock.patch.object(personal_materialize, "_SHARD_MIN_ALLELES", 2),
            mock.patch.object(personal_materialize, "_SHARD_SPAN_BP", 2000),
            mock.patch.object(personal_materialize, "ProcessPoolExecutor", ThreadPoolExecutor),
            mock.patch.object(personal_materialize, "as_completed", interrupted),
            self.assertRaises(InterruptedError),
        ):
            call_operation(MATCH_OP, {"parallel_workers": 2})
        resumed = call_operation(MATCH_OP, {"parallel_workers": 1})
        self.assertEqual(resumed["materialization_state"], "resumed_and_completed")
        fresh = call_operation(MATCH_OP, {"parallel_workers": 1, "force": True})
        self.assertEqual(resumed["coverage_audit"], fresh["coverage_audit"])
        self.assertEqual(resumed["score_summary"], fresh["score_summary"])

    def test_matching_another_chromosome_extends_same_snapshot(self):
        self.prepare()
        call_operation(MATCH_OP, {"chromosomes": ["1"]})
        combined = call_operation(MATCH_OP, {"chromosomes": ["17"]})
        self.assertEqual(combined["matched_chromosomes"], ["chr1", "chr17"])
        self.assertEqual(combined["coverage_audit"]["matched_snv_alleles"], 8)
        whole = call_operation(MATCH_OP, {})
        self.assertEqual(whole["scope"], "whole_genome")
        self.assertEqual(whole["coverage_audit"]["matched_snv_alleles"], 8)
        self.assertEqual(whole["coverage_audit"]["reference_mismatch_alleles"], 1)

    def test_offline_reuse_requires_completed_scope_and_does_not_claim_freshness(self):
        self.prepare()
        match = call_operation(MATCH_OP, {"chromosomes": ["1"]})
        path = Path(library_manager.status("alphagenome-avi-grch38")["required_paths"][0])
        path.unlink()
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError):
            cached = call_operation(MATCH_OP, {"chromosomes": ["chr1"]})
            self.assertEqual(cached["materialization_state"], "reused_personal_store")
            self.assertEqual(cached["score_summary"], match["score_summary"])
            self.assertEqual(cached["materialized_at_utc"], match["materialized_at_utc"])
            self.assertEqual(cached["evidence_envelope"]["coverage"]["consulted_sources"],
                             ["personal_alphagenome_avi_store", "active_genome_index"])
            for params in ({}, {"chromosomes": ["17"]}, {"chromosomes": ["1"], "force": True}):
                with self.subTest(params=params):
                    self.assertEqual(call_operation(MATCH_OP, params)["status"], "requires_library_install")
