"""A score identifier and a genome build do not identify a scoring file."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from unittest import mock

from genomi.capabilities.prs import score_identity, scoring_files
from genomi.operations import call_operation
from genomi.runtime.libraries import manager
from genomi.runtime.sqlite_support import connect_sqlite

from tests.support.capabilities.prs_contract import PolygenicScoreTestBase


class ScoreIdentityTests(PolygenicScoreTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.source = self._write_scoring_file()
        self.original = self.source.read_bytes()
        self.digest = hashlib.sha256(self.original).hexdigest()

    def _install(self, **options):
        return call_operation("prs.import_scoring_file", {"scoring_file": str(self.source), **options})

    def _calculate(self):
        return call_operation("prs.calculate_score", {"pgs_id": "PGS900001", "min_score_variants": 1})

    def test_changed_coefficient_requires_explicit_replacement(self) -> None:
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        self.assertEqual(self._install()["status"], "completed")
        self.assertEqual(self._calculate()["score_result"]["raw_weighted_score"], 2.0)
        self.source.write_bytes(self.original.replace(b"\t0.5\n", b"\t-4.5\n"))
        conflict = self._install()
        self.assertEqual(conflict["status"], "score_cache_conflict")
        self.assertEqual(conflict["reason"], "different_scoring_file")
        self.assertEqual(conflict["installed_scoring_file_sha256"], self.digest)
        replacement = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.assertEqual(conflict["requested_scoring_file_sha256"], replacement)
        self.assertEqual(conflict["next_actions"][0]["action"], "confirm_score_replacement")
        self.assertEqual(self._calculate()["score_result"]["raw_weighted_score"], 2.0)
        self.assertEqual(self._install(force=True)["status"], "completed")
        result = self._calculate()
        self.assertEqual(result["score_result"]["raw_weighted_score"], -8.0)
        self.assertEqual(result["polygenic_score"]["scoring_file_sha256"], replacement)

    def test_recompressed_source_and_export_refer_to_one_file(self) -> None:
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        first = self._install()
        self.assertEqual(first["score_cache"]["scoring_file_sha256"], self.digest)
        compressed = self.source.with_suffix(".txt.gz")
        compressed.write_bytes(gzip.compress(self.original, mtime=12))
        other = self._install(scoring_file=str(compressed))
        self.assertEqual(other["status"], "already_installed")
        inventory = call_operation("prs.list_imported_scores", {})
        self.assertEqual(inventory["scores"][0]["scoring_file_sha256"], self.digest)
        output = self.source.parent / "review.json"
        preview = call_operation("prs.check_score_overlap", {"pgs_id": "PGS900001", "output": str(output)})
        self.assertEqual(preview["polygenic_score"]["scoring_file_sha256"], self.digest)
        data = json.loads(output.read_bytes())
        self.assertEqual(data["polygenic_score"]["scoring_file_sha256"], self.digest)
        for row in data["score_terms"]["rows"]:
            original = self.original.splitlines()[row["source_row_number"] - 1]
            self.assertEqual(float(original.split(b"\t")[-1]), row["effect_weight"])

    def test_changed_supplementary_data_is_not_the_same_file(self) -> None:
        self.assertEqual(self._install()["status"], "completed")
        self.source.write_bytes(self.original.replace(b"common trait", b"other trait"))
        second = self._install()
        self.assertEqual(second["status"], "score_cache_conflict")
        self.assertEqual(second["reason"], "different_scoring_file")
        self.source.write_bytes(self.original)
        self.assertEqual(self._install()["status"], "already_installed")

    def test_content_check_also_applies_to_explicit_downloads(self) -> None:
        self._install()

        def fetch(url, path):
            path.write_bytes(gzip.compress(self.original.replace(b"rs1", b"rs11")))

        with mock.patch.object(scoring_files, "_download_source", side_effect=fetch):
            conflict = call_operation("prs.import_scoring_file", {
                "pgs_id": "PGS900001", "scoring_url": "https://example.test/score.txt.gz",
            })
        self.assertEqual(conflict["status"], "score_cache_conflict")
        self.assertEqual(conflict["reason"], "different_scoring_file")

    def test_changed_cached_coefficients_are_not_trusted_on_reimport(self) -> None:
        directory = Path(self._install()["score_cache"]["score_dir"])
        with connect_sqlite(scoring_files.variants_db_path(directory)) as db:
            db.execute("update score_variants set effect_weight=1.5 where variant_index=0")
        conflict = self._install()
        self.assertEqual(conflict["status"], "score_cache_conflict")
        self.assertEqual(conflict["reason"], "different_imported_rows")
        self.assertEqual(self._install(force=True)["status"], "completed")
        self.assertEqual(self._install()["status"], "already_installed")

    def test_unverified_source_never_reports_verified_reuse(self) -> None:
        directory = Path(self._install()["score_cache"]["score_dir"])
        path = scoring_files.manifest_path(directory)
        manifest = json.loads(path.read_bytes())
        manifest.pop("scoring_file_sha256")
        path.write_text(json.dumps(manifest))
        second = self._install()
        self.assertEqual(second["status"], "score_cache_conflict")
        self.assertEqual(second["reason"], "unverified_scoring_file")
        inventory = call_operation("prs.list_imported_scores", {})
        self.assertEqual(inventory["score_count"], 0)
        self.assertEqual(inventory["unavailable_scores"][0]["reason"], "unverified_scoring_file")
        self.assertEqual(self._install(force=True)["score_cache"]["scoring_file_sha256"], self.digest)

    def test_late_competing_publication_is_checked_too(self) -> None:
        publish = manager.publish_prs_scoring_file_cache
        competitor = self.source.parent / "changed.txt"
        competitor.write_bytes(self.original.replace(b"\t0.5\n", b"\t-4.5\n"))

        def race(*args, **kwargs):
            with mock.patch.object(manager, "publish_prs_scoring_file_cache", publish):
                self.assertEqual(self._install(scoring_file=str(competitor))["status"], "completed")
            return publish(*args, **kwargs)

        with mock.patch.object(manager, "publish_prs_scoring_file_cache", side_effect=race):
            decision = self._install()
        self.assertEqual(decision["status"], "score_cache_conflict")
        self.assertEqual(decision["reason"], "different_scoring_file")
        self.assertEqual(self._install(scoring_file=str(competitor))["status"], "already_installed")

    def test_ambiguous_header_does_not_choose_a_weight_or_identifier(self) -> None:
        for bad in (
            b"#pgs_id=PGS900002\n" + self.original,
            b"#Polygenic Score (PGS) ID=PGS900002\n" + self.original,
            self.original.replace(b"rsID", b" Effect_Weight "),
        ):
            with self.subTest(prefix=bad[:10]):
                self.source.write_bytes(bad)
                self.assertEqual(self._install()["status"], "invalid_scoring_file")

    def test_replacement_between_manifest_and_rows_blocks_all_consumers(self) -> None:
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        path = self.source.parent / "terms.json"
        load = scoring_files.load_variants

        def replace(folder):
            self.assertEqual(self._install(force=True)["status"], "completed")
            return load(folder)

        for operation in ("prs.calculate_score", "prs.check_score_overlap", "prs.import_reference_genotypes"):
            with self.subTest(operation=operation):
                self.source.write_bytes(self.original)
                self._install(force=True)
                self.source.write_bytes(self.original.replace(b"\t0.5\n", b"\t-4.5\n"))
                args = {"pgs_id": "PGS900001"}
                if operation == "prs.check_score_overlap":
                    args["output"] = str(path)
                with (
                    mock.patch.object(scoring_files, "load_variants", side_effect=replace),
                    mock.patch.object(manager, "prs_reference_genotypes_status", side_effect=AssertionError("panel request")),
                ):
                    blocked = call_operation(operation, args)
                self.assertEqual(blocked["status"], "requires_score_import")
                self.assertEqual(blocked["reason"], "score_changed_during_read")
                self.assertFalse(path.exists())
                new = self._calculate()
                self.assertEqual(new["score_result"]["raw_weighted_score"], -8.0)
                self.assertEqual(new["polygenic_score"]["scoring_file_sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())

    def test_modified_data_cannot_be_scored_or_exported_as_the_original(self) -> None:
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        output = self.source.parent / "terms.json"
        for field in ("effect_weight", "source_row_number", "skipped"):
            with self.subTest(field=field):
                directory = Path(self._install(force=True)["score_cache"]["score_dir"])
                if field == "skipped":
                    path = scoring_files.manifest_path(directory)
                    manifest = json.loads(path.read_bytes())
                    manifest["skipped"] = {"malformed_row": 100}
                    path.write_text(json.dumps(manifest))
                else:
                    with connect_sqlite(scoring_files.variants_db_path(directory)) as db:
                        db.execute(f"update score_variants set {field}=200 where variant_index=0")
                conflict = self._install()
                self.assertEqual(conflict["status"], "score_cache_conflict")
                self.assertEqual(conflict["reason"], "different_imported_rows")
                inventory = call_operation("prs.list_imported_scores", {})
                self.assertEqual(inventory["score_count"], 0)
                self.assertEqual(inventory["unavailable_scores"][0]["reason"], "different_imported_rows")
                for result in [
                    self._calculate(),
                    call_operation("prs.check_score_overlap", {"pgs_id": "PGS900001", "output": str(output)}),
                ]:
                    self.assertEqual(result["status"], "requires_score_import")
                    self.assertEqual(result["evidence_envelope"]["answer_readiness"], "cannot_answer_yet")
                self.assertFalse(output.exists())

    def test_import_rechecks_its_retained_copy(self) -> None:
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        directory = Path(self._install()["score_cache"]["score_dir"])
        retained = Path(scoring_files.read_manifest(directory)["source_file"])
        retained.write_bytes(self.original.replace(b"\t0.5\n", b"\t-4.5\n"))
        rejected = self._install()
        self.assertEqual(rejected["reason"], "retained_file_mismatch")
        inventory = call_operation("prs.list_imported_scores", {})
        self.assertEqual(inventory["score_count"], 0)
        self.assertEqual(inventory["unavailable_scores"][0]["reason"], "retained_file_mismatch")
        output = self.source.parent / "untrusted.json"
        for result in [
            self._calculate(),
            call_operation("prs.check_score_overlap", {"pgs_id": "PGS900001", "output": str(output)}),
        ]:
            self.assertEqual(result["status"], "requires_score_import")
            self.assertEqual(result["reason"], "retained_file_mismatch")
        self.assertFalse(output.exists())
        self.assertEqual(self._install(force=True)["status"], "completed")
        self.assertEqual(retained.read_bytes(), self.original)

    def test_recompressed_score_without_id_has_one_identity(self) -> None:
        body = self.original.partition(b"\n")[2]
        plain = self.source.parent / "model.txt"
        plain.write_bytes(body)
        first = self._install(scoring_file=str(plain))
        for timestamp in [0, 900]:
            compressed = plain.with_suffix(".txt.gz")
            compressed.write_bytes(gzip.compress(body, mtime=timestamp))
            reused = self._install(scoring_file=str(compressed))
            self.assertEqual(reused["status"], "already_installed")
            self.assertEqual(reused["pgs_id"], first["pgs_id"])
        self.assertEqual(call_operation("prs.list_imported_scores", {})["score_count"], 1)

    def test_conflicting_alleles_weights_and_concatenated_tables_are_rejected(self) -> None:
        for extra, value in [
            ("weight", "-5"), ("beta", "-5"), ("effect allele", "A"), ("non_effect_allele", "T"),
        ]:
            lines = self.original.decode().splitlines()
            lines[3] += "\t" + extra
            for i in range(4, len(lines)):
                lines[i] += "\t" + value
            self.source.write_text("\n".join(lines) + "\n")
            with self.subTest(extra=extra):
                self.assertEqual(self._install()["status"], "invalid_scoring_file")
        self.source.write_bytes(self.original + self.original)
        self.assertEqual(self._install()["status"], "invalid_scoring_file")
        self.assertEqual(call_operation("prs.list_imported_scores", {})["score_count"], 0)

    def test_weight_tokens_and_column_alignment_are_unambiguous(self):
        for value in ("1_2", "１２", "1e-400", "0.5\t1.5", '"0.5'):
            self.source.write_bytes(self.original.replace(b"\t0.5\n", f"\t{value}\n".encode()))
            with self.subTest(value=value):
                self.assertEqual(self._install()["status"], "invalid_scoring_file")
        self.source.write_bytes(self.original.replace(b"0.5", b"+5.E-1").replace(b"-0.25", b"-.25"))
        self.assertEqual(self._install()["status"], "completed")

    def test_valid_repeated_positions_and_supplementary_fields_survive(self) -> None:
        self.source.write_text(
            "chr\tpos\teffect_allele\tother_allele\teffect_weight\tbeta\tOR\torientation\n"
            "1\t100\tC\tA\t0.50\t.5\t1.65\teffect allele\n"
            "1\t100\tT\tA\t-0\t0.0\t1.00\tother allele\n"
        )
        self.assertEqual(self._install()["status"], "completed")
        self.assertEqual(self._install()["status"], "already_installed")
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        review = call_operation("prs.check_score_overlap", {"pgs_id": "PGS900001"})
        self.assertEqual([r["source_row_number"] for r in review["score_terms"]["rows"]], [2, 3])

    def test_score_coordinates_and_alleles_must_have_a_single_interpretation(self):
        columns = ("chr_name\tchr_position\tchromosome\tposition\teffect_allele\t"
                   "other_allele\treference_allele\teffect_weight")
        header = f"#pgs_id=PGS900001\n#genome_build=GRCh38\n{columns}\n"
        for row in (
            "chrchr1\t1012\t\t\tG\tA\tA\t1",
            "1\t1012\t2\t1012\tG\tA\tA\t1",
            "1\t1012\t1\t1013\tG\tA\tA\t1",
            "1\t1012\t1\t1012\tG\tA\tC\t1",
            "1\t1012\t1\t1012\tG\tG\tG\t1",
            *(f"chr1\t{pos}\t\t\tG\tA\tA\t1" for pos in ("1,2", "1,,2", "1_2", "+12", "１２")),
        ):
            with self.subTest(row=row):
                self.source.write_text(header + row + "\n")
                self.assertEqual(self._install()["status"], "invalid_scoring_file")
        self.source.write_text(header + "chr1\t1,012\t1\t1012\tG\tA\ta\t1\n")
        self.assertEqual(self._install()["status"], "completed")
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        row, = call_operation("prs.check_score_overlap", {"pgs_id": "PGS900001"})["score_terms"]["rows"]
        self.assertEqual((row["chrom"], row["pos"], row["other_allele"]), ("1", 1012, "A"))

    def test_retained_metadata_must_agree_with_the_verified_file(self):
        self.source.write_bytes(b"# Number of Variants = 4\n" + self.original)
        directory = Path(self._install()["score_cache"]["score_dir"])
        manifest = scoring_files.read_manifest(directory)
        manifest["scoring_file_metadata"].pop("variants_number", None)
        manifest["scoring_file_metadata"]["number_of_variants"] = "4"
        manifest["score_inputs_sha256"] = score_identity.inputs_digest(manifest, scoring_files.variants_db_path(directory))
        scoring_files.manifest_path(directory).write_text(json.dumps(manifest))
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        self.assertEqual(self._calculate()["reason"], "retained_file_mismatch")

    def test_previous_import_cannot_bypass_current_input_checks(self):
        # Simulate a file accepted by an earlier parser that stripped every comma.
        directory = Path(self._install()["score_cache"]["score_dir"])
        manifest = scoring_files.read_manifest(directory)
        old = self.original.replace(b"\t100\t", b"\t1,00\t")
        Path(manifest["source_file"]).write_bytes(old)
        manifest["scoring_file_sha256"] = hashlib.sha256(old).hexdigest()
        manifest["score_inputs_sha256"] = score_identity.inputs_digest(
            manifest, scoring_files.variants_db_path(directory)
        )
        scoring_files.manifest_path(directory).write_text(json.dumps(manifest))
        self._select_approved_agi(self._write_indexed_vcf("sample.vcf"))
        blocked = self._calculate()
        self.assertEqual(blocked["status"], "requires_score_import")
        self.assertEqual(blocked["reason"], "retained_file_mismatch")
