"""ClinVar inventory enrichment against synthetic local and linked evidence stores."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

from genomi.evidence import (
    extract_clinvar_candidates,
    init_evidence_db,
    query_genotype_support,
    query_population_frequency,
)
from genomi.evidence.store.clinvar_match_provenance import build_clinvar_match_payload
from genomi.evidence.store.connection import _insert_population_batch, _upsert_metadata
from genomi.runtime.external import file_metadata
from genomi.runtime.sqlite_support import connect_sqlite
from tests.support.capabilities.external_layers import EvidenceImportTestBase, _insert_genotype_support


def _match(chrom: str, alt: str, *, genotype: str = "0/1", inferred: bool = False) -> dict[str, Any]:
    allele = {"chrom": chrom, "pos": 100, "ref": "A", "alt": alt}
    sample = {**allele, "genotype": genotype, "filter": "PASS"}
    if inferred:
        sample.update(ref=None, alt=None, observed_alleles=list(genotype))
    return build_clinvar_match_payload(
        sample_variant=sample,
        clinvar={**allele, "clinical_significance": "Pathogenic", "clinvar_id": "100" + alt},
        match_basis="consumer_array_allele_inference" if inferred else "exact_allele",
        inferred_clinvar_allele=allele if inferred else None,
    )


def _frequency(
    alt: str,
    af: float,
    *,
    chrom: str = "chr1",
    ref: str = "A",
    build: str = "GRCh38",
    source: str = "alpha",
    population: str = "global",
    homozygotes: int = 0,
) -> tuple[Any, ...]:
    return (
        chrom, 100, ref, alt, build, source, "fixture", population,
        round(af * 10000), 10000, af, homozygotes, "{}", f"{source}.vcf", "2026-01-01",
    )


class CandidateEvidenceTests(EvidenceImportTestBase):
    def setUp(self) -> None:
        super().setUp()
        root = Path(os.environ["GENOMI_HOME"])
        self.db = root / "local.sqlite"
        self.matches = root / "matches.jsonl"
        init_evidence_db(self.db)

    def _link_shared_store(self) -> Path:
        shared = self.db.with_name("shared.sqlite")
        init_evidence_db(shared)
        with connect_sqlite(self.db) as db:
            _upsert_metadata(db, "shared_evidence_db", str(shared))
        return shared

    def _write(self, *rows: dict[str, Any]) -> None:
        self.matches.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        Path(f"{self.matches}.genomi-manifest.json").write_text(json.dumps({
            "sample_input_id": "synthetic-sample",
            "output_metadata": file_metadata(self.matches),
            "output_sha256": hashlib.sha256(self.matches.read_bytes()).hexdigest(),
        }))

    def test_one_connection_enriches_the_whole_selection(self) -> None:
        self._write(*[_match(str(chrom), "G") for chrom in range(1, 23)])
        _insert_genotype_support(self.db, "chr1", 100, "A", "G")
        with connect_sqlite(self.db) as db:
            _insert_population_batch(db, [_frequency("G", 0.4)])
        with patch("genomi.evidence.store.connection.connect_sqlite", wraps=connect_sqlite) as opened:
            result = extract_clinvar_candidates(self.matches, self.db)
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(len(result["candidate_inventory"]), 22)
        first = result["candidate_inventory"][0]
        self.assertEqual(first["genotype_support"]["support_status"], "supported")
        self.assertEqual(first["population_evidence"]["max_global_allele_frequency"], 0.4)

    def test_filtering_to_one_sample_cannot_attach_unscoped_genotype_support(self) -> None:
        first, second = _match("1", "G"), _match("1", "C")
        first["sample_variant"]["sample_index"] = 0
        second["sample_variant"]["sample_index"] = 1
        second["clinvar"]["clinical_significance"] = "Benign"
        self._write(first, second)
        _insert_genotype_support(self.db, "1", 100, "A", "G")
        output = self.matches.with_suffix(".json")
        for status in ("completed", "cached"):
            scan = extract_clinvar_candidates(self.matches, self.db, output, evidence_groups=["clinvar_p_lp"])
            self.assertEqual(scan["status"], status)
            (candidate,) = scan["candidate_inventory"]
            self.assertEqual(candidate["match_provenance"]["sample_call_state"], "multiple_samples")
            (call,) = candidate["match_provenance"]["sample_calls"]
            self.assertEqual((call["sample_index"], call["genotype"]), (0, "0/1"))
            self.assertEqual(candidate["genotype_support"]["support_status"], "unknown")
            self.assertEqual(candidate["genotype_support"]["stored_support"], {"status": "missing"})

    def test_population_cap_is_per_allele_after_source_and_population_filters(self) -> None:
        self._write(_match("1", "G"), _match("1", "C"))
        shared = self._link_shared_store()
        with connect_sqlite(self.db) as db:
            _insert_population_batch(db, [
                _frequency("C", 0.7, source="zeta", homozygotes=2),
                _frequency("G", 0.4, source="zeta"),
                *(_frequency("C", 0.8 if i == 499 else 0.02, population=f"a{i:03d}")
                  for i in reversed(range(500))),
            ])
        with connect_sqlite(shared) as db:
            _insert_population_batch(db, [
                _frequency("C", 0.001, chrom="1"),
                _frequency("G", 0.01),
                _frequency("G", 0.9, build="GRCh37"),
                _frequency("G", 0.9, ref="T"),
            ])

        def frequencies(**filters: str) -> list[dict[str, Any]]:
            result = extract_clinvar_candidates(self.matches, self.db, **filters)
            return [c["population_evidence"] for c in result["candidate_inventory"]]

        c, g = frequencies()
        self.assertEqual((c["record_count"], c["source_counts"]), (500, [("alpha", 500)]))
        self.assertEqual((c["max_global_allele_frequency"], c["max_allele_frequency"]), (0.001, 0.02))
        self.assertEqual(c["homozygote_row_count"], 0)
        self.assertEqual([row["source"] for row in g["global_rows"]], ["alpha", "zeta"])
        self.assertEqual(g["max_allele_frequency"], 0.4)
        self.assertEqual([row["source_path"] for row in g["freshness"]["source_versions"]],
                         ["alpha.vcf", "zeta.vcf"])

        c, g = frequencies(population="a499")
        self.assertEqual((c["record_count"], c["max_allele_frequency"]), (1, 0.8))
        self.assertIsNone(c["max_global_allele_frequency"])
        self.assertEqual((g["status"], g["record_count"]), ("missing", 0))
        self.assertEqual(g["query"]["population"], "a499")
        c, g = frequencies(population_source="zeta")
        self.assertEqual((c["max_global_allele_frequency"], c["homozygote_row_count"]), (0.7, 1))
        self.assertEqual(g["source_counts"], [("zeta", 1)])
        c, g = frequencies(population_source="alpha", population="global")
        self.assertEqual([c["record_count"], g["record_count"]], [1, 1])
        self.assertEqual([c["max_allele_frequency"], g["max_allele_frequency"]], [0.001, 0.01])

    def test_inferred_alleles_share_aliases_but_only_use_latest_private_support(self) -> None:
        self._write(_match("chrM", "G"), _match("chrM", "C", genotype="AC", inferred=True), _match("M", "C"))
        shared = self._link_shared_store()
        _insert_genotype_support(shared, "chrM", 100, "A", "C")
        _insert_genotype_support(shared, "chrM", 100, "A", "G")
        _insert_genotype_support(self.db, "chrMT", 100, "A", "C", status="weak", depth=7)
        _insert_genotype_support(self.db, "MT", 100, "A", "C")
        _insert_genotype_support(self.db, "M", 100, "A", "C")
        with connect_sqlite(self.db) as db:
            db.execute("update genotype_support set created_at = '2026-01-01' where chrom = 'MT'")
            db.execute("update genotype_support set created_at = '2026-02-01', depth = 99 where chrom = 'chrMT'")
            db.execute("update genotype_support set genome_build = 'GRCh37' where chrom = 'M'")
            _insert_population_batch(db, [_frequency("C", 0.001, chrom="MT")])
        with connect_sqlite(shared) as db:
            _insert_population_batch(db, [_frequency("C", 0.001, chrom="MT")])

        result = extract_clinvar_candidates(self.matches, self.db)
        candidates = {row["candidate_allele"]["alt"]: row for row in result["candidate_inventory"]}
        self.assertEqual(len(result["candidate_inventory"]), 2)
        merged, other = candidates["C"], candidates["G"]
        self.assertEqual(merged["match_provenance"]["sample_call_state"], "concordant")
        calls = merged["match_provenance"]["sample_calls"]
        self.assertCountEqual(
            [(call["match_basis"], call["observed_alleles"]) for call in calls],
            [("exact_allele", ["A", "C"]), ("consumer_array_allele_inference", ["A", "C"])],
        )
        self.assertCountEqual([row["chrom"] for row in merged["clinvar"]["records"]], ["M", "chrM"])
        # Alone, each assay retains its input spelling. Both must still find the
        # same population and most recent sample evidence across aliases.
        self._write(_match("M", "C"))
        first, = extract_clinvar_candidates(self.matches, self.db)["candidate_inventory"]
        self._write(_match("chrM", "C", genotype="AC", inferred=True))
        inferred, = extract_clinvar_candidates(self.matches, self.db)["candidate_inventory"]
        for candidate, chrom in [(first, "M"), (inferred, "chrM"), (merged, "MT")]:
            frequency = candidate["population_evidence"]
            self.assertEqual((frequency["query"]["chrom"], frequency["record_count"]), (chrom, 2))
            self.assertIn("population_frequency_rare", candidate["tags"])
            support = candidate["genotype_support"]
            self.assertEqual((support["source"], support["support_status"]), ("private_db", "weak"))
            self.assertEqual(support["stored_support"]["created_at"], "2026-02-01")
            self.assertEqual(support["stored_support"]["depth"], 7)
            self.assertEqual(support["stored_support"]["evidence_boundaries"]["support_status"], "weak")
        self.assertEqual(inferred["variant"]["observed_alleles"], ["A", "C"])
        self.assertEqual(other["genotype_support"]["support_status"], "not_checked")
        self.assertEqual(other["population_evidence"]["status"], "missing")
        compact = result["candidates_by_evidence_group"][0]["candidates"]
        self.assertEqual(
            [(row["variant"], row["genotype_support"], row["global_allele_frequency"]) for row in compact],
            [("MT-100-A-C", "weak", 0.001), ("chrM-100-A-G", "not_checked", None)],
        )

    def test_two_inferred_alleles_at_one_site_remain_distinct_in_review_groups(self) -> None:
        self._write(*[_match("1", alt, inferred=True, genotype="CG") for alt in ("C", "G")])
        result = extract_clinvar_candidates(self.matches, self.db)
        expected = {"variant:1-100-A-C", "variant:1-100-A-G"}
        self.assertEqual({row["candidate_id"] for row in result["candidate_matrix"]}, expected)
        groups = result["candidate_review_groups"]["groups"]
        self.assertEqual({cid for g in groups for cid in g["candidate_ids"]}, expected)

    def test_review_groups_and_buckets_include_candidates_beyond_the_display_limit(self) -> None:
        self._write(_match("1", "C"), _match("1", "G", genotype="1/1"))
        _insert_genotype_support(self.db, "chr1", 100, "A", "C")
        with connect_sqlite(self.db) as db:
            _insert_population_batch(db, [_frequency("C", 0.01, homozygotes=1)])

        result = extract_clinvar_candidates(self.matches, self.db, limit=1)
        self.assertEqual([c["candidate_allele"]["alt"] for c in result["candidate_inventory"]], ["G"])
        self.assertEqual(result["summary"]["selected_candidate_variants"], 2)
        self.assertIn(["clinvar_p_lp_population_context_needed", 1], result["summary"]["bucket_counts"])
        self.assertIn(["quality_or_low_call_support_context", 1], result["summary"]["bucket_counts"])
        groups = result["candidate_review_groups"]["groups"]
        carrier = next(group for group in groups if group["group_type"] == "carrier_relevance")
        self.assertEqual(carrier["candidate_ids"], ["variant:1-100-A-C"])
        self.assertIn("population_homozygotes_present", carrier["population_flags"])
        self.assertEqual(carrier["interpretation_gates"]["population_frequency"]["state"], "present")
        self.assertEqual(carrier["interpretation_gates"]["genotype_support"]["state"], "present")

    def test_tied_sources_and_support_timestamps_follow_single_allele_queries(self) -> None:
        self._write(_match("chr1", "C"))
        shared = self._link_shared_store()
        for db_path, offset in [(self.db, 0.0), (shared, 0.1)]:
            with connect_sqlite(db_path) as db:
                _insert_population_batch(db, [
                    _frequency("C", 0.01 + offset, chrom="chr1"),
                    _frequency("C", 0.02 + offset, chrom="1"),
                    _frequency("C", 0.03 + offset, chrom="1"),
                ])
        _insert_genotype_support(self.db, "chr1", 100, "A", "C", status="weak", depth=7)
        _insert_genotype_support(self.db, "1", 100, "A", "C", status="supported", depth=40)

        with connect_sqlite(self.db) as db:
            db.execute("analyze")
        args = (self.db, "chr1", 100, "A", "C")
        frequencies = query_population_frequency(*args)["records"]
        latest = query_genotype_support(*args)["latest"]
        candidate = extract_clinvar_candidates(self.matches, self.db)["candidate_inventory"][0]
        self.assertEqual(
            [row["allele_frequency"] for row in candidate["population_evidence"]["global_rows"]],
            [row["allele_frequency"] for row in frequencies],
        )
        support = candidate["genotype_support"]
        self.assertEqual(support["support_status"], latest["support_status"])
        self.assertEqual(support["stored_support"]["depth"], latest["sample_observation"]["depth"])
        self.assertEqual(support["accepted_report_evidence_classes"], latest["accepted_report_evidence_classes"])

    def test_population_limit_breaks_ties_consistently_across_chromosome_spellings(self) -> None:
        self._write(_match("chr1", "C"))
        with connect_sqlite(self.db) as db:
            _insert_population_batch(db, [
                _frequency("C", 0.1, chrom="chr1", homozygotes=1),
                *(_frequency("C", 0.0001, chrom="1") for _ in range(500)),
            ])
        for source in (None, "alpha"):
            with self.subTest(source=source):
                query = query_population_frequency(self.db, "chr1", 100, "A", "C", source=source, limit=500)
                scan = extract_clinvar_candidates(self.matches, self.db, population_source=source)
                evidence = scan["candidate_inventory"][0]["population_evidence"]
                self.assertEqual(evidence["record_count"], 500)
                self.assertEqual(
                    evidence["max_global_allele_frequency"],
                    max(row["allele_frequency"] for row in query["records"]),
                )
                self.assertEqual(
                    evidence["homozygote_row_count"],
                    sum(row["homozygote_count"] > 0 for row in query["records"]),
                )
