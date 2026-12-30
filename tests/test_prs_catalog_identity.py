"""Bind a catalog request, its downloaded table and any reuse to the same score."""

import gzip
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
