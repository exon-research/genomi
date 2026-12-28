"""A host-provided score review must be complete and safe to reuse."""

import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from genomi import GenomeTables
from genomi.tables import TableError


class ScoreTableTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.client = GenomeTables(self.publish, workspace=self.home)
        self.count = 2
        self.document = {
            "agi_snapshot_id": "example",
            "sample_qc": {"check": 1},
            "score_terms": {
                "total": self.count,
                "rows": [
                    {"term": 'λ\n"rows":[', "record": {"depth": 17}},
                    {"term": "]}}\n", "record": None},
                ],
            },
        }

    def publish(self, name, params):
        self.assertEqual(name, "prs.check_score_overlap")
        self.file = Path(params["output"])
        self.file.write_bytes(self.data)
        return {"score_terms_export": {
            "sha256": hashlib.sha256(self.data).hexdigest(),
            "size_bytes": len(self.data),
            "row_count": self.count,
        }}

    def test_concurrent_passes_and_preexisting_hosts(self):
        complete = json.dumps(self.document, ensure_ascii=False, separators=(",", ":")).encode()
        start = b'"rows":['
        framed = complete.replace(start, start + b"\n").replace(b'},{', b'},\n{')[:-3] + b"\n]}}\n"
        wrapped = complete.replace(start, start + b"\n")
        for data in (complete, framed, wrapped, framed.rstrip(), json.dumps(self.document, indent=3).encode()):
            with self.subTest(data=data[:60]), self.client as genome:
                self.data = data
                self.assertEqual(json.loads(data), self.document)
                table = genome.check_score_overlap("PGS900123")
                self.assertEqual(table.metadata["score_terms"], {"total": 2})
                self.assertEqual(table.metadata["sample_qc"], self.document["sample_qc"])
                expected = self.document["score_terms"]["rows"]
                left = iter(table)
                row = next(left)
                row["record"]["depth"] = None
                self.assertEqual(list(table), expected)
                self.assertEqual(list(left), expected[1:])
                self.file.write_bytes(data + b" ")
                with self.assertRaises(TableError):
                    next(iter(table))
            self.assertEqual(list(self.home.iterdir()), [])

    def test_empty_selection(self):
        self.count = 0
        self.data = b'{"agi_snapshot_id":"empty","score_terms":{"total":0,"rows":[\n]}}\n'
        with self.client as genome:
            table = genome.check_score_overlap("PGS900123")
            self.assertEqual((len(table), list(table)), (0, []))
            self.assertEqual(table.metadata["agi_snapshot_id"], "empty")

    def test_integrity_receipt_alone_cannot_certify_malformed_terms(self):
        prefix = b'{"agi_snapshot_id":"example","score_terms":{"total":2,"rows":[\n'
        for tail in (
            b"{}\n{}\n]}}\n", b"{}", b"{},\n{}\n", b"{}\n]}}\n",
            b'{},\n{"x":NaN}\n]}}\n', b'{},\n{"x":1e999}\n]}}\n',
            b"{},\n{},\n]}}\n", b"{},\n[]\n]}}\n", b"{},\n{}\n]}}\n{}",
            b"{},\n{},\n{}\n]}}\n", b'{},\n{"x":}\n]}}\n',
        ):
            self.data = prefix + tail
            with self.subTest(tail=tail), self.client as genome, self.assertRaises(TableError):
                genome.check_score_overlap("PGS900123")
        self.data = json.dumps(self.document).encode()
        self.count = 1
        with self.client as genome, self.assertRaises(TableError):
            genome.check_score_overlap("PGS900123")


    def test_another_array_cannot_substitute_for_score_terms(self):
        self.count = 1
        self.data = (b'{"agi_snapshot_id":"a","score_terms":{"total":1,"rows":[]},'
                     b'"metadata":{"rows":[\n{"unrelated":1}\n]}}\n')
        with self.client as genome, self.assertRaises(TableError):
            genome.check_score_overlap("PGS900123")

    def test_edit_within_one_filesystem_timestamp_tick(self):
        # Simulate two writes of the same length whose stat fields coincide.
        with patch("genomi.tables._fingerprint", side_effect=lambda s: (s.st_dev, s.st_ino, s.st_size)):
            self.test_interrupted_read_cannot_mix_two_versions()

    def test_interrupted_read_cannot_mix_two_versions(self):
        self.count = 3
        prefix = b'{"agi_snapshot_id":"a","score_terms":{"total":3,"rows":[\n'
        self.data = prefix + b'{"x":1},\n{"text":"' + b"a" * 300000 + b'"},\n{"x":3}\n]}}\n'
        with self.client as genome:
            table = genome.check_score_overlap("PGS900123")
            reader = iter(table)
            self.assertEqual(next(reader), {"x": 1})
            with self.file.open("r+b") as f:
                f.seek(self.data.rindex(b"3"))
                f.write(b"9")
            with self.assertRaises(TableError):
                list(reader)
            self.file.unlink()
            with self.assertRaises(TableError):
                list(table)
