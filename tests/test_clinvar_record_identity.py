"""Synthetic joins with more than one observation or source record per allele."""

from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
from typing import Any

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.source_intake import parse_source
from genomi.evidence import (
    build_clinvar_annotation_index,
    extract_clinvar_candidates,
    import_clinvar_vcf,
    match_clinvar_variants,
    match_clinvar_variants_from_active_genome_index,
)
from genomi.evidence.store.clinvar_compaction import bind_installed_clinvar
from genomi.interfaces.presentation import present_result
from genomi.runtime.libraries import manager
from tests import test_multi_intake as multi
from tests.support.capabilities.external_layers import EvidenceImportTestBase

LOW = "criteria_provided,_single_submitter"
HIGH = "reviewed_by_expert_panel"
HEADER = "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO"
SITE = "1\t101\trs10\tA\tC\t.\tPASS\t.\tGT:DP:GQ\t"


def assertion(variation: int, label: str, review: str, gene: str, condition: str, identifiers: str = "") -> str:
    info = f"ALLELEID=900;CLNSIG={label};CLNREVSTAT={review};GENEINFO={gene}:1;CLNDN={condition}"
    if identifiers:
        info += ";CLNDISDB=" + identifiers
    return f"1\t101\t{variation}\tA\tC\t.\tPASS\t{info}"


class ClinVarRecordIdentityTests(EvidenceImportTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.root = Path(os.environ["GENOMI_HOME"])
        self.root.mkdir(parents=True)
        self.db = self.root / "evidence.sqlite"
        self.matches = self.root / "matches.jsonl"

    def import_records(self, *records: str) -> None:
        source = self.root / "reference.vcf"
        source.write_text(HEADER + "\n" + "\n".join(records) + "\n")
        import_clinvar_vcf(source, self.db, source_version="20251201")

    def sample(self, *calls: str, name: str = "sample", samples: str = "SAMPLE"):
        vcf = self.root / f"{name}.vcf"
        vcf.write_text(HEADER + "\tFORMAT\t" + samples + "\n" + "\n".join(calls) + "\n")
        agi_path = self.root / f"{name}.sqlite"
        create_active_genome_index(vcf, agi_path, genome_build="GRCh38")
        return vcf, open_reader(agi_path, need=ActiveGenomeIndexNeed.VARIANT, genome_build="GRCh38")

    def test_unbounded_matching_replaces_limited_cache_and_keeps_source_identifiers(self) -> None:
        expected = {
            str(index): f"MedGen:C{index},OMIM:{index}|MONDO:{index}" if index % 2 else None
            for index in range(101, 130)
        }
        self.import_records(*[
            assertion(int(identifier), "Pathogenic", LOW, "ONE", f"trait_{identifier}", value or "")
            for identifier, value in reversed(expected.items())
        ])
        vcf, reader = self.sample(SITE + "0/1:40:90")
        for match, source in (
            (match_clinvar_variants_from_active_genome_index, reader),
            (match_clinvar_variants, vcf),
        ):
            with self.subTest(matcher=match.__name__):
                output = self.root / "inventory.json"
                limited = match(source, self.db, self.matches, max_evidence_per_allele=4)
                self.assertEqual(limited["stats"]["written_records"], 4)
                small = extract_clinvar_candidates(self.matches, self.db, output)
                self.assertEqual(small["summary"]["total_match_records"], 4)
                full = match(source, self.db, self.matches)
                self.assertEqual(full["stats"]["matched_alleles"], 1)
                self.assertEqual(full["stats"]["written_records"], len(expected))
                self.assertEqual(match(source, self.db, self.matches)["status"], "cached")
                rows = [json.loads(line)["clinvar"] for line in self.matches.read_text().splitlines()]
                self.assertEqual({r["clinvar_id"]: r["condition_identifiers"] for r in rows}, expected)
                inventory = extract_clinvar_candidates(self.matches, self.db, output)
                self.assertEqual(inventory["summary"]["total_match_records"], len(expected))
                (candidate,) = inventory["candidate_inventory"]
                (annotation,) = build_clinvar_annotation_index(self.matches)["annotations"]
                self.assertEqual(candidate["clinvar"], annotation["clinvar"])
                (row,) = inventory["candidates_by_evidence_group"][0]["candidates"]
                for projection in (candidate["clinvar"], row):
                    self.assertEqual(set(projection["clinvar_ids"]), set(expected))
                    self.assertEqual(set(projection["conditions"]), {f"trait_{i}" for i in expected})
                self.assertEqual({r["clinvar_id"]: r["condition_identifiers"] for r in row["clinvar_records"]}, expected)

    def test_shared_library_keeps_each_record_identifier_and_revalidates_cached_projection(self) -> None:
        # Cover multiple compressed INFO blocks in the installed library.
        path = Path(manager.status("clinvar-grch38")["required_paths"][0])
        path.parent.mkdir(parents=True, exist_ok=True)
        records = [assertion(i, "Benign", HIGH, "ONE", "trait", f"MONDO:{i}") for i in range(1, 150)]
        with gzip.open(path, "wt") as handle:
            header = HEADER.replace("#CHROM", "##fileDate=2025-12-01\n##reference=GRCh38\n#CHROM")
            handle.write(header + "\n" + "\n".join(records) + "\n")
        bind_installed_clinvar(self.db, "GRCh38")
        _, reader = self.sample(SITE + "0/1:45:60")
        output = self.root / "inventory.json"

        def scan():
            materialized = match_clinvar_variants_from_active_genome_index(reader, self.db, self.matches)
            inventory = extract_clinvar_candidates(self.matches, self.db, output)
            return materialized, inventory

        first, inventory = scan()
        self.assertEqual(first["stats"]["written_records"], len(records))
        cached, replay = scan()
        self.assertEqual((cached["status"], replay["status"]), ("cached", "cached"))
        self.assertEqual(replay["candidates_by_evidence_group"], inventory["candidates_by_evidence_group"])
        self.assertEqual(
            {r["clinvar_id"]: r["condition_identifiers"] for r in replay["candidate_inventory"][0]["clinvar"]["records"]},
            {str(i): f"MONDO:{i}" for i in range(1, 150)},
        )
        for result in (first, inventory):
            manifest_path = Path(result["manifest_path"])
            manifest = json.loads(manifest_path.read_text())
            manifest["rule_set_version"] = "different_record_projection"
            manifest_path.write_text(json.dumps(manifest))
        refreshed, rebuilt = scan()
        self.assertEqual((refreshed["status"], rebuilt["status"]), ("completed", "completed"))
        self.assertEqual(rebuilt["candidates_by_evidence_group"], inventory["candidates_by_evidence_group"])

    def test_review_strength_and_condition_remain_bound_to_their_source_record(self) -> None:
        self.import_records(
            assertion(100, "Pathogenic", LOW, "ONE", "first", "MONDO:5"),
            assertion(200, "Benign", HIGH, "TWO", "second", "MONDO:6"),
        )
        _, reader = self.sample(SITE + "0/1:45:80")
        match_clinvar_variants_from_active_genome_index(reader, self.db, self.matches)
        scan = extract_clinvar_candidates(self.matches, self.db)
        (candidate,) = scan["candidate_inventory"]
        self.assertEqual(candidate["clinvar_triage_score"], 103)
        self.assertEqual(
            {item for item in candidate["buckets"] if item.endswith("_review")},
            {"clinvar_p_lp_low_or_missing_review"},
        )
        bucket = next(b for b in scan["candidate_buckets"] if b["bucket"] == "clinvar_p_lp_low_or_missing_review")
        (example,) = bucket["example_variants"]
        self.assertEqual((example["genes"], example["clinvar_ids"]), (["ONE"], ["100"]))
        self.assertEqual(example["variant"]["genotype"], "0/1")
        groups = scan["candidate_review_groups"]["groups"]
        self.assertEqual({(g["gene"], g["condition"]) for g in groups}, {("ONE", "first"), ("TWO", "second")})
        self.assertEqual(
            {
                (g["group_type"], g["gene"], tuple(g["clinvar_ids"]), g["interpretation_gates"]["source_review"]["state"])
                for g in groups if g["group_type"] != "quality_or_population_context"
            },
            {("carrier_relevance", "ONE", ("100",), "low"), ("benign_or_counterevidence", "TWO", ("200",), "high")},
        )
        presented = present_result("clinvar.scan_candidates", scan)["candidates_by_evidence_group"]
        self.assertEqual(
            {g["group"]: (r["clinvar_ids"], r["genes"], r["conditions"], r["review_status"])
             for g in presented for r in g["candidates"]},
            {
                "clinvar_p_lp": (["100"], ["ONE"], ["first"], [LOW]),
                "clinvar_benign": (["200"], ["TWO"], ["second"], [HIGH]),
            },
        )

    def test_distinct_assertions_share_one_observed_genotype_within_a_group(self) -> None:
        self.import_records(
            assertion(100, "Pathogenic", HIGH, "ONE", "first"),
            assertion(200, "Likely_pathogenic", LOW, "ONE", "first"),
        )
        _, reader = self.sample(SITE + "0/1:35:40")
        match_clinvar_variants_from_active_genome_index(reader, self.db, self.matches)
        scan = extract_clinvar_candidates(self.matches)
        group = next(row for row in scan["candidate_review_groups"]["groups"] if row["group_type"] == "carrier_relevance")
        self.assertEqual(group["zygosity_counts"], [["heterozygous", 1]])
        self.assertEqual(dict(group["review_status_counts"]), {HIGH: 1, LOW: 1})
        self.assertEqual(group["interpretation_gates"]["source_review"]["state"], "mixed_low")
        self.assertEqual(group["clinvar_ids"], ["100", "200"])
        self.assertEqual(
            {r["clinvar_id"]: (r["clinical_significance"], r["review_status"]) for r in group["clinvar_records"]},
            {"100": ("Pathogenic", HIGH), "200": ("Likely_pathogenic", LOW)},
        )

    def repeated_scan(self, *calls: str) -> dict[str, Any]:
        self.import_records(assertion(100, "Pathogenic", LOW, "ONE", "first"))
        results = []
        for index, ordered in enumerate((calls, reversed(calls))):
            _, reader = self.sample(*ordered, name=f"order{index}")
            match_clinvar_variants_from_active_genome_index(reader, self.db, self.matches)
            scan = extract_clinvar_candidates(self.matches, self.db)
            (annotation,) = build_clinvar_annotation_index(self.matches)["annotations"]
            (candidate,) = scan["candidate_inventory"]
            self.assertEqual(annotation["variant"], candidate["variant"])
            self.assertEqual(annotation["match_provenance"], candidate["match_provenance"])
            results.append(scan)
        for field in ("summary", "candidate_inventory", "candidates_by_evidence_group", "candidate_review_groups"):
            self.assertEqual(results[0][field], results[1][field])
        return results[0]

    def test_discordant_calls_withhold_zygosity_and_keep_both_source_observations(self) -> None:
        scan = self.repeated_scan(SITE + "0/1:45:60", SITE + "1/1:90:99")
        self.assertEqual(scan["summary"]["total_match_records"], 2)
        (row,) = scan["candidates_by_evidence_group"][0]["candidates"]
        self.assertEqual(row["sample_call_state"], "discordant")
        self.assertEqual({(call["genotype"], call["depth"]) for call in row["sample_calls"]}, {("0/1", 45), ("1/1", 90)})
        self.assertIsNone(row["genotype"])
        self.assertIsNone(row["homozygous_alternate"])
        self.assertEqual(row["genotype_support"], "unknown")
        self.assertEqual(
            {group["group_type"] for group in scan["candidate_review_groups"]["groups"]},
            {"observed_condition", "quality_or_population_context"},
        )
        for group in scan["candidate_review_groups"]["groups"]:
            self.assertEqual(group["zygosity_counts"], [["unknown", 1]])
            self.assertEqual(group["interpretation_gates"]["zygosity"]["state"], "missing")
            self.assertEqual(group["clinical_significance_counts"], [["Pathogenic", 1]])
            self.assertEqual(group["match_basis_counts"], [["exact_allele", 2]])

    def test_concordant_calls_compare_copies_across_alt_vectors_and_keep_one_whole_call(self) -> None:
        scan = self.repeated_scan(SITE + "0/1:7:99", SITE.replace("\tC\t", "\tG,C\t") + "2/0:45:60")
        (row,) = scan["candidates_by_evidence_group"][0]["candidates"]
        self.assertEqual(row["sample_call_state"], "concordant")
        self.assertEqual((row["match_basis"], row["genotype"]), ("multiallelic_alt", "2/0"))
        self.assertEqual((row["depth"], row["genotype_quality"]), (45, 60))
        self.assertEqual(row["sample_calls"][0]["observed_alleles"], ["C", "A"])
        self.assertEqual(len(row["sample_calls"]), 2)
        self.assertIn("heterozygous_p_lp_context_needed", scan["candidate_inventory"][0]["buckets"])

    def test_matching_samples_are_not_pooled_as_one_patient(self) -> None:
        self.import_records(assertion(100, "Pathogenic", HIGH, "ONE", "first"))
        vcf, reader = self.sample(SITE + "0/1:40:90\t0/1:44:88", samples="FIRST\tSECOND")
        for match, source in ((match_clinvar_variants, vcf), (match_clinvar_variants_from_active_genome_index, reader)):
            with self.subTest(matcher=match.__name__):
                match(source, self.db, self.matches)
                scan = extract_clinvar_candidates(self.matches)
                (row,) = scan["candidates_by_evidence_group"][0]["candidates"]
                self.assertEqual(row["sample_call_state"], "multiple_samples")
                self.assertEqual({call["sample_index"] for call in row["sample_calls"]}, {0, 1})
                self.assertIsNone(row["genotype"])

    def test_disjoint_matches_keep_sample_calls_without_a_personal_carrier_summary(self) -> None:
        info = f"CLNSIG=Pathogenic;CLNREVSTAT={HIGH};GENEINFO=ONE:1;CLNDN=first"
        self.import_records(
            f"1\t201\t11\tA\tC\t.\tPASS\t{info}",
            f"1\t210\t12\tAC\tTT\t.\tPASS\t{info}",
            f"1\t210\t13\tAC\tGA\t.\tPASS\t{info}",
        )
        vcf, reader = self.sample(
            "1\t201\t.\tA\tC\t.\tPASS\t.\tGT:DP:GQ\t0/1:70:99\t0/0:50:80",
            "1\t210\t.\tAC\tTT,GA\t.\tPASS\t.\tGT:DP:GQ\t0/1:70:99\t0/2:50:80",
            samples="A\tB",
        )
        expected = {"C": (0, "0/1", ["A", "C"]), "TT": (0, "0/1", ["AC", "TT"]), "GA": (1, "0/2", ["AC", "GA"])}
        for match, source in ((match_clinvar_variants, vcf), (match_clinvar_variants_from_active_genome_index, reader)):
            with self.subTest(matcher=match.__name__):
                match(source, self.db, self.matches)
                pairs = [json.loads(line) for line in self.matches.read_text().splitlines()]
                self.assertEqual(
                    {p["sample_variant"]["alt"]: p["match_provenance"].get("locus_issue") for p in pairs},
                    dict.fromkeys(expected),
                )
                scan = extract_clinvar_candidates(self.matches, self.db)
                public = present_result("clinvar.scan_candidates", scan)
                self.assertEqual(public["evidence_envelope"]["query_scope"]["sample_call_state"], "multiple_samples")
                self.assertIsNone(scan["top_observed_candidate"])
                self.assertEqual(public["candidate_review_groups"]["group_count"], 0)
                (group,) = public["candidates_by_evidence_group"]
                self.assertEqual((group["group"], group["selected"]), ("clinvar_p_lp", 3))
                observed = {}
                for row in group["candidates"]:
                    self.assertEqual(row["sample_call_state"], "multiple_samples")
                    self.assertEqual(row["genotype_support"], "unknown")
                    self.assertIsNone(row["genotype"])
                    self.assertIsNone(row["homozygous_alternate"])
                    (call,) = row["sample_calls"]
                    observed[row["variant"].split("-")[-1]] = (call["sample_index"], call["genotype"], call["observed_alleles"])
                self.assertEqual(observed, expected)
                annotations = build_clinvar_annotation_index(self.matches)["annotations"]
                for record in [*annotations, *scan["candidate_inventory"]]:
                    self.assertIsNone(record["variant"]["genotype"])
                    self.assertEqual(record["match_provenance"]["sample_call_state"], "multiple_samples")

    def test_one_matching_sample_does_not_turn_a_cohort_into_a_personal_scan(self) -> None:
        self.import_records(assertion(100, "Pathogenic", HIGH, "ONE", "first"))
        vcf, reader = self.sample(SITE + "0/0:40:90\t1/1:44:88", samples="A\tB")
        for match, source in ((match_clinvar_variants, vcf), (match_clinvar_variants_from_active_genome_index, reader)):
            with self.subTest(matcher=match.__name__):
                match(source, self.db, self.matches)
                scan = extract_clinvar_candidates(self.matches)
                (row,) = scan["candidates_by_evidence_group"][0]["candidates"]
                self.assertEqual(row["sample_call_state"], "multiple_samples")
                self.assertIsNone(row["genotype"])
                (call,) = row["sample_calls"]
                self.assertEqual((call["sample_index"], call["genotype"]), (1, "1/1"))

    def test_combined_one_person_index_keeps_calls_from_different_source_labels(self) -> None:
        self.import_records(
            assertion(11, "Pathogenic", HIGH, "ONE", "first"),
            assertion(12, "Pathogenic", HIGH, "ONE", "first").replace("\t101\t", "\t201\t"),
        )
        sources = multi.group(
            multi.vcf(self.root / "one.vcf", "1 101 . A C . PASS . GT:DP:GQ 0/1:35:90", sample="SAMPLE"),
            multi.vcf(self.root / "two.vcf", "1 201 . A C . PASS . GT:DP:GQ 0/1:45:80", sample="synthetic"),
        )
        reader = multi.opened(parse_source(sources, genome_build="GRCh38", auto_reference_fasta=False))
        match_clinvar_variants_from_active_genome_index(reader, self.db, self.matches)
        scan = extract_clinvar_candidates(self.matches)
        rows = scan["candidates_by_evidence_group"][0]["candidates"]
        self.assertEqual([(row["genotype"], row["depth"]) for row in rows], [("0/1", 35), ("0/1", 45)])
        review = next(g for g in scan["candidate_review_groups"]["groups"] if g["group_type"] == "carrier_relevance")
        self.assertEqual(review["zygosity_counts"], [["heterozygous", 2]])

    def test_locus_conflict_is_bound_to_the_sample_even_when_both_carry_the_same_alt(self) -> None:
        self.import_records(assertion(100, "Pathogenic", HIGH, "ONE", "first"))
        _, reader = self.sample(
            SITE + "0/1:40:90\t0/1:44:88",
            SITE + "0/0:40:90\t0/1:44:88",
            samples="A\tB",
        )
        match_clinvar_variants_from_active_genome_index(reader, self.db, self.matches)
        pairs = [json.loads(line) for line in self.matches.read_text().splitlines()]
        self.assertEqual(
            {p["sample_variant"]["sample_index"]: p["match_provenance"].get("locus_issue") for p in pairs},
            {0: "conflicting_genotypes", 1: None},
        )
        scan = extract_clinvar_candidates(self.matches)
        (row,) = scan["candidates_by_evidence_group"][0]["candidates"]
        self.assertEqual(
            {call["sample_index"]: call.get("locus_issue") for call in row["sample_calls"]},
            {0: "conflicting_genotypes", 1: None},
        )

    def test_historical_conflict_terms_filter_like_current_terms_and_preserve_source_labels(self) -> None:
        labels = ("Conflicting_interpretations_of_pathogenicity|protective", "Conflicting_classifications_of_pathogenicity")
        reviews = ("criteria_provided,_conflicting_interpretations", "criteria_provided,_conflicting_classifications")
        self.import_records(*[assertion(i, label, reviews[i], "ONE", "first") for i, label in enumerate(labels)])
        _, reader = self.sample(SITE + "0/1:50:99")
        match_clinvar_variants_from_active_genome_index(reader, self.db, self.matches)
        scan = extract_clinvar_candidates(self.matches, evidence_groups=["clinvar_conflicting"])
        (row,) = scan["candidates_by_evidence_group"][0]["candidates"]
        self.assertEqual(set(row["clinical_significance"]), set(labels))
        self.assertEqual(set(row["review_status"]), set(reviews))
        self.assertEqual({record["clinvar_id"] for record in row["clinvar_records"]}, {"0", "1"})
        self.assertEqual(scan["candidate_inventory"][0]["clinvar_triage_score"], 77)
        for group in scan["candidate_review_groups"]["groups"]:
            self.assertEqual(group["interpretation_gates"]["source_review"]["state"], "conflicting")
