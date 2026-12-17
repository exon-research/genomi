"""Depth tracks are per member and never imply an allele call."""

from contextlib import closing
import sqlite3

from genomi.active_genome_index.depth_storage import store_depth
from genomi.active_genome_index.site_depth import measure


def test_fragment_coverage_is_sparse_and_deduplicated():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        store_depth(db, 0, [("1", 8, 10, 9), ("1", 12, 14, 10)])
        sites = [("1", pos) for pos in (12, 10, 8, 8, 11)]
        rows = measure(db, sites)
        assert [(r["pos"], r["fragment_depth"], r["state"]) for r in rows] == [
            (8, 9, "insufficient_site_depth"), (10, 9, "insufficient_site_depth"), (12, 10, "meets_depth_only")
        ]
        store_depth(db, 1, [("1", 8, 14, 11)])
        assert measure(db, sites) == []
