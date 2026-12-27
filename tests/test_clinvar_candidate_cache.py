"""Exercise the ClinVar candidate cache against disposable, public fixture data."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import Mock, patch

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.genotype_qc import (
    assess_genotype_support,
    assess_genotype_support_from_agi,
    assess_region_callability_from_agi,
    assess_sample_qc_from_agi,
)
from genomi.active_genome_index.revisions import ActiveGenomeIndexArtifactIntegrityError
from genomi.evidence import (
    connect_evidence,
    extract_clinvar_candidates,
    import_clinvar_vcf,
    import_population_vcf,
    match_clinvar_variants,
    match_clinvar_variants_from_active_genome_index,
    query_genotype_support,
)
from tests.support.capabilities.external_layers import (
    TINY_CLINVAR,
    TINY_POPULATION,
    TINY_VCF,
    EvidenceImportTestBase,
)


class ClinVarCandidateReuseTests(EvidenceImportTestBase):
    def setUp(self):
        super().setUp()
        self.root = Path(os.environ["GENOMI_HOME"])
        self.agi_path = self.root / "sample.sqlite"
        self.db = self.root / "evidence.sqlite"
        self.matches = self.root / "matches.jsonl"
        self.output = self.root / "candidates.json"
        create_active_genome_index(TINY_VCF, self.agi_path, genome_build="GRCh38")
        import_clinvar_vcf(TINY_CLINVAR, self.db, source_version="first")
        self.match(self.agi_path)

    def match(self, agi_path):
        reader = open_reader(agi_path, need=ActiveGenomeIndexNeed.VARIANT, genome_build="GRCh38")
        return match_clinvar_variants_from_active_genome_index(reader, self.db, self.matches)

    def scan(self, **options):
        return extract_clinvar_candidates(self.matches, self.db, self.output, **options)

    def support(self, pos=10257, alt="C", min_depth=10, chrom="chr1"):
        return assess_genotype_support_from_agi(
            self.agi_path, chrom, pos, "A", alt, evidence_db=self.db,
            genome_build="GRCh38", min_depth=min_depth,
        )

    def test_region_qc_and_other_alt_do_not_change_candidate_evidence(self):
        initial = self.scan()
        for _ in range(2):
            assess_region_callability_from_agi(
                self.agi_path, "X:101397803-101407925", evidence_db=self.db, genome_build="GRCh38"
            )
        assess_sample_qc_from_agi(self.agi_path, evidence_db=self.db, genome_build="GRCh38")
        self.support(alt="G")
        self.assertEqual(self.match(self.agi_path)["status"], "cached")
        repeated = self.scan()
        self.assertEqual(repeated["status"], "cached")
        self.assertEqual(repeated["candidates_by_evidence_group"], initial["candidates_by_evidence_group"])

    def test_latest_support_wins_across_chromosome_spellings(self):
        for chrom, min_depth, expected in [("1", 10, "supported"), ("chr1", 100, "weak"), ("1", 10, "supported")]:
            with self.subTest(chrom=chrom, min_depth=min_depth, expected=expected):
                self.assertEqual(self.support(chrom=chrom, min_depth=min_depth)["support_status"], expected)
                self.assertEqual(self.scan()["candidate_inventory"][0]["genotype_support"]["support_status"], expected)

    def test_alias_support_refresh_and_equivalent_query_reuse(self):
        self.assertEqual(self.scan()["candidate_inventory"][0]["genotype_support"]["support_status"], "not_checked")
        self.support()
        first_support = self.scan()["candidate_inventory"][0]["genotype_support"]
        self.assertEqual(first_support["support_status"], "supported")
        self.support()
        latest = query_genotype_support(self.db, "1", 10257, "A", "C")["latest"]
        self.assertEqual(latest["created_at"], first_support["stored_support"]["created_at"])
        repeated = self.scan()
        self.assertEqual(repeated["status"], "cached")
        self.assertEqual(repeated["candidates_by_evidence_group"][0]["candidates"][0]["genotype_support"], "supported")
        self.support(min_depth=100)
        changed = self.scan()
        self.assertEqual(changed["candidate_inventory"][0]["genotype_support"]["support_status"], "weak")
        self.assertEqual(changed["candidate_matrix"][0]["supporting_evidence"][0]["genotype_support"]["support_status"], "weak")

    def test_changed_support_with_unchanged_timestamp(self):
        with patch("genomi.active_genome_index.genotype_qc.utc_now", return_value="2026-05-01T00:00:00+00:00"):
            self.support()
            self.assertEqual(self.scan()["candidate_inventory"][0]["genotype_support"]["support_status"], "supported")
            self.support(min_depth=100)
        refreshed = self.scan()
        self.assertEqual(refreshed["candidate_inventory"][0]["genotype_support"]["support_status"], "weak")
        self.assertEqual(refreshed["candidates_by_evidence_group"][0]["candidates"][0]["genotype_support"], "weak")

    def test_focus_after_truncation_and_return_to_default(self):
        initial = self.scan(limit=1)
        self.assertEqual(initial["summary"]["selected_candidate_variants"], 2)
        self.assertEqual(initial["candidate_inventory"][0]["variant"]["pos"], 10257)
        benign = self.scan(limit=1, evidence_groups=["clinvar_benign"])
        self.assertEqual(benign["summary"]["selected_candidate_variants"], 1)
        self.assertEqual(json.loads(self.output.read_text())["selection"], benign["selection"])
        self.assertEqual(benign["candidate_inventory"][0]["variant"]["pos"], 10250)
        self.assertEqual(benign["summary"]["available_evidence_group_counts"], [["clinvar_vus", 1], ["clinvar_benign", 1]])
        empty = self.scan(limit=1, evidence_groups=["clinvar_p_lp"])
        self.assertEqual(empty["coverage_state"], "in_scope_empty")
        self.assertEqual(empty["candidate_review_groups"]["group_count"], 0)
        again = self.scan(limit=1)
        self.assertEqual(again["status"], "cached")
        self.assertEqual(again["candidates_by_evidence_group"], initial["candidates_by_evidence_group"])
        self.assertEqual(again["candidate_review_groups"], initial["candidate_review_groups"])
        self.assertEqual(json.loads(self.output.read_text())["selection"], again["selection"])

    def test_explicit_groups_report_how_the_selection_was_made(self):
        first = self.scan()
        self.assertTrue(first["selection"]["default_groups_applied"])
        groups = first["selection"]["selected_evidence_groups"]
        explicit = self.scan(evidence_groups=groups)
        self.assertFalse(explicit["selection"]["default_groups_applied"])
        self.assertEqual(explicit["candidates_by_evidence_group"], first["candidates_by_evidence_group"])

    def test_support_outside_emitted_rows_changes_full_bucket_counts(self):
        initial = self.scan(limit=1)
        self.assertEqual(dict(initial["summary"]["bucket_counts"])["quality_or_low_call_support_context"], 2)
        self.support(pos=10250)
        changed = self.scan(limit=1)
        self.assertEqual(dict(changed["summary"]["bucket_counts"])["quality_or_low_call_support_context"], 1)
        focused = self.scan(evidence_groups=["clinvar_benign"])
        self.assertEqual(focused["candidate_inventory"][0]["genotype_support"]["support_status"], "supported")

    def test_repeated_scans_do_not_share_frequency_or_quality_policy(self):
        from genomi.operations.registry.table import get_operation
        from genomi.runtime.research_parameters import research_parameters

        import_population_vcf(TINY_POPULATION, self.db, source="panel")
        properties = get_operation("clinvar.scan_candidates").input_schema["properties"]
        first = self.scan()["candidate_inventory"][0]
        self.assertIn("population_frequency_common", first["tags"])
        with research_parameters(properties, {"common_frequency_min": 0.1, "min_depth": 10000}):
            strict = self.scan()["candidate_inventory"][0]
            self.assertFalse("population_frequency_common" in strict["tags"])
            self.assertEqual(strict["variant"], first["variant"])
            self.assertNotEqual(strict["buckets"], first["buckets"])
        self.assertEqual(self.scan()["candidate_inventory"][0], json.loads(json.dumps(first)))

    def test_linked_population_replacement_with_unchanged_count_date_and_version(self):
        shared = self.root / "shared.sqlite"
        revised = self.root / "revised.vcf"
        revised.write_text(TINY_POPULATION.read_text().replace("AC=10,4", "AC=60,4").replace("AF=0.05,", "AF=0.30,"))
        with connect_evidence(self.db, attach_shared=False) as conn:
            conn.execute("insert into metadata values ('shared_evidence_db', ?)", (json.dumps(str(shared)),))
        with patch("genomi.evidence.store.population.utc_now", return_value="2026-05-01T00:00:00+00:00"):
            import_population_vcf(TINY_POPULATION, shared, source="panel")
            first = self.scan()
            self.assertEqual(first["candidate_inventory"][0]["population_evidence"]["max_global_allele_frequency"], 0.05)
            import_population_vcf(revised, shared, source="panel", force=True)
        refreshed = self.scan()
        self.assertEqual(refreshed["candidate_inventory"][0]["population_evidence"]["max_global_allele_frequency"], 0.30)
        self.assertEqual(refreshed["candidates_by_evidence_group"][0]["candidates"][0]["global_allele_frequency"], 0.30)

    def match_other_sample(self, agi_path):
        alternate = self.root / "other.vcf"
        alternate.write_text(TINY_VCF.read_text().replace("0/1:60:86:42,18", "1/1:60:86:0,60"))
        create_active_genome_index(alternate, agi_path, genome_build="GRCh38", reuse_existing=False)
        self.match(agi_path)

    def test_agi_identity_isolates_same_allele_in_one_evidence_database(self):
        self.support(min_depth=100)
        self.assertEqual(self.scan()["candidate_inventory"][0]["genotype_support"]["support_status"], "weak")
        self.match_other_sample(self.root / "other.sqlite")
        current = self.scan()["candidate_inventory"][0]
        self.assertEqual(current["variant"]["genotype"], "1/1")
        self.assertEqual(current["genotype_support"]["support_status"], "not_checked")
        self.match(self.agi_path)
        self.assertEqual(self.scan()["candidate_inventory"][0]["genotype_support"]["support_status"], "weak")

    def test_rebuilt_index_at_the_same_path_has_its_own_support(self):
        self.support(min_depth=100)
        self.assertEqual(self.scan()["candidate_inventory"][0]["genotype_support"]["support_status"], "weak")
        self.match_other_sample(self.agi_path)
        current = self.scan()["candidate_inventory"][0]
        self.assertEqual(current["variant"]["genotype"], "1/1")
        self.assertEqual(current["genotype_support"]["support_status"], "not_checked")

    def test_stale_reader_cannot_publish_matches_for_a_rebuilt_index(self):
        reader = open_reader(self.agi_path, need=ActiveGenomeIndexNeed.VARIANT, genome_build="GRCh38")
        self.match_other_sample(self.agi_path)
        current = self.matches.read_bytes()
        with self.assertRaises(ActiveGenomeIndexArtifactIntegrityError):
            match_clinvar_variants_from_active_genome_index(reader, self.db, self.matches)
        with self.assertRaisesRegex(ValueError, "selected Active Genome Index snapshot"):
            self.scan(expected_agi_snapshot_id=reader.readiness["agi_snapshot_id"])
        self.assertEqual(self.matches.read_bytes(), current)
        self.assertEqual(self.scan()["candidate_inventory"][0]["variant"]["genotype"], "1/1")

    def test_vcf_evidence_stays_bound_when_original_is_offline_and_index_queries_continue(self):
        vcf = self.root / "raw.vcf"
        vcf.write_bytes(TINY_VCF.read_bytes())
        match_clinvar_variants(vcf, self.db, self.matches)
        assess_genotype_support(
            vcf, "1", 10257, "A", "C", agi_path=self.agi_path, evidence_db=self.db, genome_build="GRCh38",
        )
        self.assertEqual(self.scan()["candidate_inventory"][0]["genotype_support"]["support_status"], "supported")
        vcf.unlink()
        self.support(min_depth=100)
        self.assertEqual(self.scan()["candidate_inventory"][0]["genotype_support"]["support_status"], "weak")

    def test_replaced_vcf_cannot_use_support_from_the_previous_index(self):
        vcf = self.root / "raw.vcf"
        vcf.write_bytes(TINY_VCF.read_bytes())
        self.support()
        vcf.write_text(TINY_VCF.read_text().replace("0/1:60:86:42,18", "1/1:3:4:0,3"))
        match_clinvar_variants(vcf, self.db, self.matches)
        with self.assertRaisesRegex(ValueError, "agi_source_mismatch"):
            assess_genotype_support(
                vcf, "1", 10257, "A", "C", agi_path=self.agi_path, evidence_db=self.db, genome_build="GRCh38",
            )
        candidate = self.scan()["candidate_inventory"][0]
        self.assertEqual(candidate["variant"]["genotype"], "1/1")
        self.assertEqual(candidate["genotype_support"]["support_status"], "not_checked")

    def test_unbound_matches_cannot_inherit_another_genomes_support(self):
        self.support(min_depth=100)
        self.match_other_sample(self.root / "other.sqlite")
        copied = self.root / "copied.jsonl"
        copied.write_bytes(self.matches.read_bytes())
        current = extract_clinvar_candidates(copied, self.db, self.output)["candidate_inventory"][0]
        self.assertEqual(current["variant"]["genotype"], "1/1")
        self.assertEqual(current["genotype_support"]["support_status"], "not_checked")

    def test_cross_build_evidence_follows_the_sample_locus(self):
        import_clinvar_vcf(TINY_CLINVAR, self.db, genome_build="GRCh37", source_version="alternate", force=True)
        import_population_vcf(TINY_POPULATION, self.db, source="panel", genome_build="GRCh38")
        self.support(pos=10250)
        self.support(pos=10257, min_depth=100)
        reader = open_reader(self.agi_path, need=ActiveGenomeIndexNeed.VARIANT, genome_build="GRCh38")

        def lifter(source, target):
            shift = {("GRCh38", "GRCh37"): 7, ("GRCh37", "GRCh38"): -7}[source, target]
            return Mock(chain_sha256="a" * 64, lift_span=lambda chrom, pos, length: (chrom, pos + shift, "+"))

        with patch("genomi.runtime.liftover.get_liftover", side_effect=lifter):
            match_clinvar_variants_from_active_genome_index(
                reader, self.db, self.matches, genome_build="GRCh38", cache_genome_build="GRCh37"
            )
        candidate = self.scan()["candidate_inventory"][0]
        self.assertEqual(candidate["match_provenance"]["primary_match_basis"], "liftover_exact_allele")
        self.assertEqual(candidate["variant"]["pos"], 10250)
        self.assertEqual(candidate["population_evidence"]["max_global_allele_frequency"], 0.10)
        self.assertEqual(candidate["genotype_support"]["support_status"], "supported")
        self.support(pos=10250, min_depth=100)
        self.assertEqual(self.scan()["candidate_inventory"][0]["genotype_support"]["support_status"], "weak")

    def test_current_release_controls_groups_and_match_identity(self):
        self.assertEqual(self.scan(evidence_groups=["clinvar_p_lp"])["summary"]["selected_candidate_variants"], 0)
        revised = self.root / "revised.clinvar.vcf"
        revised.write_text(TINY_CLINVAR.read_text().replace("Uncertain_significance", "Pathogenic"))
        import_clinvar_vcf(revised, self.db, source_version="second", force=True)
        self.assertEqual(self.match(self.agi_path)["clinvar_evidence"]["source_version"], "second")
        updated = self.scan(evidence_groups=["clinvar_p_lp"])
        self.assertEqual(updated["candidate_inventory"][0]["clinvar"]["clinvar_ids"], ["67890"])
        self.assertEqual(updated["summary"]["available_evidence_group_counts"], [["clinvar_p_lp", 1], ["clinvar_benign", 1]])

    def test_damaged_display_output_is_recovered_before_delivery(self):
        first = self.scan()
        self.output.write_text("{}")
        recovered = self.scan()
        self.assertEqual(recovered["candidates_by_evidence_group"], first["candidates_by_evidence_group"])
        self.assertEqual(json.loads(self.output.read_text())["selection"], first["selection"])

    def test_replacing_matches_with_same_length_and_modified_time_refreshes_ids(self):
        copied = self.root / "copied.jsonl"
        copied.write_bytes(self.matches.read_bytes())
        self.matches = copied
        self.assertEqual(self.scan()["candidate_inventory"][0]["clinvar"]["clinvar_ids"], ["67890"])
        previous = copied.stat()
        copied.write_bytes(copied.read_bytes().replace(b"67890", b"87654"))
        os.utime(copied, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        self.assertEqual(self.scan()["candidate_inventory"][0]["clinvar"]["clinvar_ids"], ["87654"])

    def test_altered_matches_are_repaired_from_the_approved_index(self):
        original = self.matches.read_bytes()
        previous = self.matches.stat()
        self.matches.write_bytes(original.replace(b"67890", b"87654"))
        os.utime(self.matches, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        self.assertEqual(self.match(self.agi_path)["status"], "completed")
        self.assertEqual(self.matches.read_bytes(), original)

    def test_mismatched_manifest_cannot_link_private_support(self):
        self.support(min_depth=100)
        manifest = Path(f"{self.matches}.genomi-manifest.json")
        original = manifest.read_bytes()
        self.match_other_sample(self.root / "other.sqlite")
        manifest.write_bytes(original)
        with self.assertRaises(ValueError):
            self.scan()

    def test_invalid_cache_bytes_are_rebuilt(self):
        original = self.scan()
        Path(original["manifest_path"]).write_bytes(b"\xff\xfe")
        refreshed = self.scan()
        self.assertEqual(refreshed["status"], "completed")
        self.assertEqual(refreshed["candidates_by_evidence_group"], original["candidates_by_evidence_group"])
        self.assertEqual(self.scan()["status"], "cached")

    def test_overlapping_output_does_not_modify_inputs(self):
        for path in (self.db, self.agi_path, self.matches, Path(f"{self.matches}.genomi-manifest.json")):
            before = path.read_bytes()
            with self.subTest(path=path), self.assertRaises(ValueError):
                extract_clinvar_candidates(self.matches, self.db, path)
            self.assertEqual(path.read_bytes(), before)

    def test_match_writers_preserve_both_inputs(self):
        reader = open_reader(self.agi_path, need=ActiveGenomeIndexNeed.VARIANT, genome_build="GRCh38")
        for path in (self.db, self.agi_path):
            before = path.read_bytes()
            with self.subTest(path=path), self.assertRaises(ValueError):
                match_clinvar_variants_from_active_genome_index(reader, self.db, path)
            self.assertEqual(path.read_bytes(), before)

    def test_match_and_candidate_outputs_preserve_linked_stores_even_for_empty_selections(self):
        shared = self.root / "linked.sqlite"
        import_population_vcf(TINY_POPULATION, shared, source="panel")
        with connect_evidence(self.db, attach_shared=False) as conn:
            conn.execute("insert into metadata values ('shared_evidence_db', ?)", (json.dumps(str(shared)),))
        reader = open_reader(self.agi_path, need=ActiveGenomeIndexNeed.VARIANT, genome_build="GRCh38")
        for write in (
            lambda: match_clinvar_variants_from_active_genome_index(reader, self.db, shared),
            lambda: match_clinvar_variants(TINY_VCF, self.db, shared),
            lambda: extract_clinvar_candidates(self.matches, self.db, shared),
            lambda: extract_clinvar_candidates(self.matches, self.db, shared, evidence_groups=["clinvar_p_lp"]),
        ):
            with self.assertRaisesRegex(ValueError, "separate from the evidence inputs"):
                write()
            with connect_evidence(shared) as db:
                self.assertGreater(db.execute("select count(*) from population_frequencies").fetchone()[0], 0)
