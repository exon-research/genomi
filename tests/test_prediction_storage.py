"""Exercise lossless prediction storage with synthetic observations."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from genomi.capabilities.variant.effect_prediction import personal_store, prediction_storage
from genomi.runtime.sqlite_support import connect_sqlite

SELECT = """select chrom_code, pos, allele_code, raw_score, phred, flags, depth,
                   genotype_quality, genotype, filter, observation_count
            from allele_predictions order by chrom_code, pos, allele_code"""
ROWS = [
    (1, 100, 1, -0.03868, 1.06466, 0, None, None, "1", ".", 1),
    (1, 100, 2, -0.00123456789, 19.999999999999996, 1, 22, 33, "0/1", "PASS", 2),
    (1, 101, 0, 2.71, 20.0, 3, 0, 0, "0|1", "LowQual", 1),
    (1, 102, 4, 0.0, 0.0, 1, 45, 55, None, None, 1),
    (1, 103, 4, 0.123456789012345, 48.18, 1, 35, 47, "1/2", "0", 1),
]


class PredictionStorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "scores.sqlite"

    def flat_store(self, rows):
        with connect_sqlite(self.path) as con:
            con.execute("pragma journal_mode=wal")
            con.execute("create table metadata (key text primary key, value text not null)")
            personal_store.write_metadata(con, {"library_version": "test"})
            con.execute("""
                create table allele_predictions (
                    chrom_code integer, pos integer, allele_code integer, raw_score real, phred real,
                    flags integer, depth integer, genotype_quality integer, genotype text,
                    filter text, observation_count integer, primary key (chrom_code, pos, allele_code)
                ) without rowid""")
            con.executemany("insert into allele_predictions values (?,?,?,?,?,?,?,?,?,?,?)", rows)
            personal_store.ensure_query_indexes(con)

    def test_repack_reduces_size_and_preserves_scores_quality_and_repeat_queries(self):
        rows = [*ROWS, *((1, i, 3, -0.0372, 1.11839, 1, 32, 99, "0/1", "PASS", 1) for i in range(200, 10200))]
        self.flat_store(rows)
        size = self.path.stat().st_size
        personal_store.compact_if_needed(self.path, expected_count=len(rows))
        self.assertLess(self.path.stat().st_size, size * 0.8)
        self.assertEqual(personal_store.read_metadata(self.path), {"library_version": "test"})
        with personal_store.open_readonly(self.path) as con:
            self.assertEqual([tuple(row) for row in con.execute(SELECT)], rows)
            self.assertEqual(personal_store.compute_score_summary(con)["count_phred_ge_20"], 2)
            self.assertEqual(con.execute("pragma integrity_check").fetchone()[0], "ok")
        with personal_store.open_writable(self.path) as con:
            personal_store.replace_chromosome_predictions(con, "chr1", [(*row, None, None) for row in ROWS])
            self.assertEqual([tuple(row) for row in con.execute(SELECT)], ROWS)

    def test_failed_comparison_rolls_back_every_row(self):
        self.flat_store(ROWS)
        broken = prediction_storage._INSERT + " (select * from original_predictions where pos <> 101) as"
        with (
            patch.object(prediction_storage, "_INSERT", broken),
            self.assertRaisesRegex(ValueError, "verification failed"),
        ):
            personal_store.compact_if_needed(self.path, expected_count=len(ROWS))
        with personal_store.open_readonly(self.path) as con:
            self.assertEqual([tuple(row) for row in con.execute(SELECT)], ROWS)
            self.assertEqual(con.execute("pragma integrity_check").fetchone()[0], "ok")

    def test_incomplete_store_is_rejected_before_reuse(self):
        self.flat_store(ROWS)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            personal_store.compact_if_needed(self.path, expected_count=len(ROWS) + 1)
        with connect_sqlite(self.path) as con:
            con.execute("drop table allele_predictions")
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            personal_store.compact_if_needed(self.path, expected_count=0)
