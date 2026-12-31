"""Standalone host callback contract and whole-table integrity."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from genomi.tables import EvidenceTable, GenomeTables, TableError


class TableHostTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        self.snapshot = "one"
        self.receipt = {}
        self.data = json.dumps({"records": []}).encode() + b"\n"
        self.client = GenomeTables(self.host, workspace=self.workspace)

    def host(self, name, params):
        self.assertEqual(name, "active_genome_index.join_sites")
        self.assertEqual(params["genome_build"], "GRCh38")
        self.file = Path(params["output"])
        self.assertTrue(self.file.is_relative_to(self.workspace))
        self.assertEqual(self.file.parent.stat().st_mode & 0o777, 0o700)
        self.input = Path(params["sites"]).read_text()
        data = self.data
        self.file.write_bytes(data)
        return {"agi_snapshot_id": self.snapshot, "joined_sites_export": {
            "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "row_count": 1, **self.receipt,
        }}

    def read(self, **options):
        return self.client.join_sites([{"chrom": 1, "pos": 1}], genome_build="GRCh38", **options)

    def test_receipt_verification_and_workspace_lifetime(self):
        with self.assertRaises(RuntimeError):
            self.read()
        with self.client:
            first = self.read()
            self.assertEqual(self.input, "chrom\tpos\n1\t1\n")
            self.assertEqual(list(first), [{"records": []}])
            self.assertEqual(list(first), [{"records": []}])
            self.file.write_text('{"records":[1]}\n')
            with self.assertRaises(TableError):
                list(first)
            with self.assertRaises(RuntimeError):
                with self.client:
                    self.read()
        self.assertEqual(list(self.workspace.iterdir()), [])
        with self.assertRaisesRegex(RuntimeError, "original GenomeTables block"):
            list(first)

    def test_jsonl_final_row_counts_with_or_without_a_trailing_newline(self):
        with self.client:
            for ending in (b"", b"\n"):
                with self.subTest(ending=ending):
                    self.data = b'{"id":1}\n{"id":2}' + ending
                    self.receipt = {"row_count": 2}
                    table = self.read()
                    self.assertEqual(len(table), 2)
                    self.assertEqual(list(table), [{"id": 1}, {"id": 2}])
            self.data = b'{"id":1}\n{"id":2}'
            self.receipt = {"row_count": 1}
            with self.assertRaises(TableError):
                self.read()

    def test_jsonl_only_yields_evidence_objects(self):
        with self.client:
            for data in (b"null\n", b"[]\n", b"{broken}\n"):
                with self.subTest(data=data):
                    self.data = data
                    with self.assertRaises(TableError) as caught:
                        list(self.read())
                    self.assertEqual(caught.exception.result["agi_snapshot_id"], self.snapshot)

    def test_jsonl_edit_cannot_reach_a_reader_even_with_unchanged_stat(self):
        path = self.workspace / "export"
        data = b'{"a":1}\n{"b":"' + b"x" * 310000 + b'"}\n'
        path.write_bytes(data)
        receipt = {
            "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "row_count": 2,
        }
        with mock.patch("genomi.tables._fingerprint", side_effect=lambda s: (s.st_dev, s.st_ino, s.st_size)):
            table = EvidenceTable({}, path, receipt, score=False)
            rows = iter(table)
            self.assertEqual(next(rows), {"a": 1})
            with path.open("r+b") as stream:
                stream.seek(-5, 2)
                stream.write(b"z")
            with self.assertRaises(TableError):
                next(rows)

    def test_closing_a_reader_releases_only_its_file_and_exit_closes_the_rest(self):
        with self.client:
            table = self.read()
            opened = []
            original = Path.open

            def observe(path, *args, **kwargs):
                stream = original(path, *args, **kwargs)
                if path == self.file:
                    opened.append(stream)
                return stream

            with mock.patch.object(Path, "open", observe):
                early, paused, unopened = iter(table), iter(table), iter(table)
                self.assertEqual(next(early), next(paused))
                early.close()
                self.assertEqual([reader.closed for reader in opened], [True, False])
            self.assertEqual(list(table), [{"records": []}])
        self.assertTrue(all(reader.closed for reader in opened))
        self.snapshot = "another"
        with self.client:
            self.assertEqual(self.read().result["agi_snapshot_id"], "another")
            for rows in (paused, unopened, iter(table)):
                with self.assertRaisesRegex(RuntimeError, "original GenomeTables block"):
                    next(rows)
        self.assertEqual(list(self.workspace.iterdir()), [])

    def test_receipt_damage_snapshot_change_and_paging_are_visible(self):
        with self.client:
            for bad in ({"size_bytes": 2}, {"row_count": 8}, {"sha256": "bad"}):
                with self.subTest(bad=bad), self.assertRaises(TableError):
                    self.receipt = bad
                    self.read()
            self.receipt = {}
            self.read()
            for identity in (None, "", "two"):
                with self.subTest(identity=identity), self.assertRaises(TableError):
                    self.snapshot = identity
                    self.read()
            self.assertEqual(self.client.agi_snapshot_id, "one")
            for conflict in ({"cursor": "a"}, {"offset": 1}, {"output": "foo"}):
                with self.subTest(conflict=conflict), self.assertRaises(ValueError):
                    self.read(**conflict)
        self.snapshot = "two"
        with self.client:
            self.assertEqual(len(self.read()), 1)
            self.assertEqual(self.client.agi_snapshot_id, "two")

    def test_denial_or_inaccessible_file_cannot_look_empty(self):
        for response in ({"error": "needs_approval"}, {"joined_sites_export": {}, "agi_snapshot_id": "one"}):
            with self.subTest(response=response), self.assertRaises(TableError) as caught:
                with GenomeTables(lambda *args: response, workspace=self.workspace) as genome:
                    genome.join_sites([{"chrom": 1, "pos": 1}], genome_build="GRCh38")
            self.assertEqual(caught.exception.result, response)
            self.assertEqual(list(self.workspace.iterdir()), [])

    def test_reject_ambiguous_in_memory_inputs_before_dispatch(self):
        for rows in ([], [{}], [1], [{1: 1}], [{"x": 1}, {"y": 2}], [{"x": 1}, {"x": 1, "y": 2}],
                     [{"x": "#label"}], [{"x": "\r"}], [{"x\n": 1}], [{"x": []}], [{"x": "1\t2"}]):
            with self.subTest(rows=rows), self.assertRaises(ValueError), self.client:
                self.client.join_sites(rows, genome_build="GRCh38")
            self.assertEqual(list(self.workspace.iterdir()), [])
