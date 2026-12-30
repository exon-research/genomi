"""Bind a catalog request, its downloaded table and any reuse to the same score."""

import gzip
import json
from pathlib import Path
from unittest import mock

from genomi.capabilities.prs import pgs_catalog, scoring_files
from genomi.operations import call_operation
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase


class CatalogIdentityTests(PolygenicScoreTestBase):
    def setUp(self):
        super().setUp()
        self.params = {"pgs_id": "PGS900001"}
        self.reply = {
            "id": "PGS900001", "variants_number": 4, "genome_build": "GRCh38",
            "ftp_scoring_file": "https://example.test/score.txt.gz",
        }
        self.file = self._write_scoring_file(harmonized=False)
        self.enterContext(mock.patch.object(pgs_catalog, "_fetch_json", return_value=self.reply))
        self.download = self.enterContext(mock.patch.object(
            scoring_files, "_download_source",
            side_effect=lambda url, path: path.write_bytes(gzip.compress(self.file.read_bytes())),
        ))

    def test_every_exact_operation_requires_the_requested_catalog_record(self):
        for returned in ("PGS900002", None):
            self.reply["id"] = returned
            for tool in ("prs.fetch_score_metadata", "prs.search_scores", "prs.import_scoring_file"):
                with self.subTest(returned=returned, tool=tool):
                    result = call_operation(tool, self.params)
                    self.assertEqual(result["status"], "source_unavailable")
                    self.assertEqual(result["source_status"]["error"], "catalog_score_id_mismatch")
        self.download.assert_not_called()

    def test_malformed_reply_is_a_source_failure(self):
        with mock.patch.object(pgs_catalog, "_fetch_json", side_effect=ValueError("truncated")):
            result = call_operation("prs.fetch_score_metadata", self.params)
        self.assertEqual(result["status"], "source_unavailable")
        self.assertEqual(result["source_status"]["error"], "invalid_catalog_score_response")

    def test_catalog_counts_include_skipped_rows_and_apply_on_reuse(self):
        self.file.write_text(self.file.read_text().replace("rs1\tC", "rs1\t<DEL>"))
        first = call_operation("prs.import_scoring_file", self.params)
        self.assertEqual(first["score_cache"]["variant_count"], 3)
        self.assertEqual(call_operation("prs.import_scoring_file", self.params)["status"], "already_installed")
        self.download.assert_called_once()
        self.reply["variants_number"] = 9
        for force in (False, True):
            result = call_operation("prs.import_scoring_file", {**self.params, "force": force})
            self.assertEqual(result["status"], "invalid_scoring_file")
            self.assertEqual(result["reason"], "catalog_variant_count_mismatch")

    def test_harmonized_download_needs_harmonized_columns(self):
        self.reply.update(genome_build="GRCh37", ftp_harmonized_scoring_files={
            "GRCh38": {"positions": "https://example.test/hm.txt.gz"},
        })
        result = call_operation("prs.import_scoring_file", self.params)
        self.assertEqual(result["status"], "invalid_scoring_file")
        self.assertEqual(result["reason"], "catalog_coordinate_basis_mismatch")
        self.file = self._write_scoring_file()
        self.assertEqual(call_operation("prs.import_scoring_file", self.params)["status"], "completed")

    def test_cached_catalog_claims_must_still_fit_the_installed_terms(self):
        first = call_operation("prs.import_scoring_file", self.params)
        path = Path(first["score_cache"]["manifest_path"])
        original = path.read_text()
        for key, value, reason in (
            ("pgs_id", "PGS900002", "catalog_score_id_mismatch"),
            ("variant_count", 5, "catalog_variant_count_mismatch"),
        ):
            manifest = json.loads(original)
            manifest["pgs_catalog_metadata"][key] = value
            path.write_text(json.dumps(manifest))
            blocked = call_operation("prs.import_reference_genotypes", self.params)
            self.assertEqual(blocked["status"], "requires_score_import")
            self.assertEqual(blocked["score_cache_status"]["validation"]["reason"], reason)

    def test_catalog_lookup_compares_a_local_copy_before_reuse(self):
        path = self._write_scoring_file(filename="custom.txt", harmonized=False)
        path.write_text(path.read_text().replace("0.5", "0.01"))
        self.assertEqual(call_operation("prs.import_scoring_file", {"scoring_file": str(path)})["status"], "completed")
        result = call_operation("prs.import_scoring_file", self.params)
        self.assertEqual(result["status"], "score_cache_conflict")
        self.assertEqual(result["reason"], "different_scoring_file")
        self.download.assert_called_once()
