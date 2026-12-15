"""Exercise the grouped depth writer and the reader-owned interval view on synthetic runs."""

from __future__ import annotations

import sqlite3
import zlib

import pytest

from genomi.active_genome_index.depth_storage import depth_rows, requires_depth_rebuild, store_depth
from genomi.active_genome_index.multi_evidence import tracks
from genomi.active_genome_index.source_intake.multi_records import initialize


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        create table metadata(key text, value text);
        create table records(chrom, pos, end, ref, alt, genotype, depth, genotype_quality, filter, info);
    """)
    initialize(conn)
    conn.executemany("insert into agi_members(member,role) values (?,?)", [(2, "alignment"), (1, "reads_1")])
    try:
        yield conn
    finally:
        conn.close()


def test_seek_across_blocks_and_preserve_per_member_depth(db):
    # More than two blocks of runs with irregular gaps, depth changes and a long span.
    runs = [("chr1", i * 6 + 1, i * 6 + (i % 6) + 1, (i % 91) + 1) for i in range(10240)]
    runs += [("chr1", 100_000, 1_000_000, 1 << 48), ("chr1", 1_000_001, 1_000_002, 1)]
    store_depth(db, 2, iter(runs))
    store_depth(db, 1, [("1", 1, 900_000, 275), ("1", 900_001, 1_000_001, 12)])
    count, payload_bytes = db.execute("select count(*),sum(length(payload)) from agi_depth_blocks").fetchone()
    assert 2 < count < len(runs)
    assert payload_bytes < len(runs)
    combined = sorted(
        [(pos, 2, end, depth) for _, pos, end, depth in runs] + [(1, 1, 900_000, 275), (900_001, 1, 1_000_001, 12)]
    )
    expected = [dict(member=m, chrom="1", pos=p, end=e, depth=d) for p, m, e, d in combined]
    assert list(depth_rows(db, "chr1", 1, 1_000_002)) == expected
    for left, right in [(1, 5), (24_550, 24_690), (59_601, 59_602), (97_900, 98_000), (899_999, 1_000_001)]:
        selected = [dict(row, pos=max(row["pos"], left), end=min(row["end"], right)) for row in expected
                    if row["pos"] <= right and row["end"] >= left]
        result = tracks(db, "1", left, right, limit=len(selected))
        assert result["alignment_depth"] == selected
        assert result.get("truncated", []) == []
    clipped = tracks(db, "chr1", 24_550, 24_690, limit=2)
    assert clipped["truncated"] == ["alignment_depth"]
    assert clipped["alignment_depth"] == tracks(db, "1", 24_550, 24_690)["alignment_depth"][:2]


def test_sparse_tracks_allow_empty_regions_and_mitochondrial_aliases(db):
    assert list(depth_rows(db, "1", 1, 10)) == []
    store_depth(db, 1, [])
    store_depth(db, 2, [("chrM", 15, 25, 2048), ("chrM", 99, 103, 30), ("chrX", 10, 11, 9)])
    assert tracks(db, "MT", 16, 21)["alignment_depth"] == [
        {"member": 2, "chrom": "M", "pos": 16, "end": 21, "depth": 2048}
    ]
    assert list(depth_rows(db, "chrMT", 26, 98)) == []
    assert list(depth_rows(db, "X", 10, 10))[0]["depth"] == 9
    assert list(depth_rows(db, "Y", 1, 10)) == []


@pytest.mark.parametrize("damage", [
    lambda blob: blob[:-1],
    lambda blob: blob + b"surplus",
    lambda blob: zlib.compress(zlib.decompress(blob)[:-1]),
    lambda blob: zlib.compress(zlib.decompress(blob) + b"\x00"),
    lambda blob: zlib.compress(b"0" * 1_000_000),
])
def test_corrupt_block_cannot_yield_partial_evidence(db, damage):
    store_depth(db, 2, [("1", 5, 6, 22), ("1", 7, 22, 19)])
    blob = db.execute("select payload from agi_depth_blocks").fetchone()[0]
    db.execute("update agi_depth_blocks set payload=?", (damage(blob),))
    with pytest.raises(ValueError, match="invalid_agi_depth_block"):
        next(depth_rows(db, "1", 5, 5))


def test_member_swapped_block_is_rejected(db):
    store_depth(db, 2, [("1", 9, 10, 30)])
    db.execute("update agi_depth_blocks set member=1")
    with pytest.raises(ValueError, match="invalid_agi_depth_block"):
        tracks(db, "1", 9, 10)


def test_rebuild_gate_requires_existing_depth_evidence(db):
    assert not requires_depth_rebuild(db)
    db.execute("create table agi_depth(member,chrom,pos,end,depth)")
    assert not requires_depth_rebuild(db)
    db.execute("insert into agi_depth values (2,'1',123,126,9)")
    assert requires_depth_rebuild(db)
    with pytest.raises(ValueError, match="agi_depth_rebuild_required"):
        tracks(db, "1", 124, 126)
