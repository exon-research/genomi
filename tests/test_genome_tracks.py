"""End-to-end streaming projection fixtures. No private data or network required."""

from contextlib import closing
import json
import sqlite3

import pysam
import pytest

from genomi.active_genome_index import genome_tracks as tracks
from genomi.active_genome_index.source_intake import projection


@pytest.fixture
def reference(tmp_path):
    path = tmp_path / "reference.fa"
    path.write_text(">chr1\n" + "ACGT" * 100 + "\n")
    pysam.faidx(str(path))
    return path


@pytest.mark.parametrize("fmt", ["bam", "cram"])
def test_position_counts_and_bounded_exceptions_survive_offline(
    tmp_path, reference, fmt
):
    path = tmp_path / ("calls." + fmt)
    header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [{"SN": "chr1", "LN": 400}],
    }
    with pysam.AlignmentFile(
        str(path),
        "wc" if fmt == "cram" else "wb",
        header=header,
        reference_filename=str(reference),
    ) as out:
        for idx, (flag, cigar, seq, quality, mq) in enumerate(
            [
                (0, "4M", "ACGT", "IIII", 60),
                (16, "4M", "ATGT", "I5!I", 20),
                (0, "4M", "ATGT", "IIII", 19),
                (0, "4M", "ACGT", "IIII", 255),
                (0, "1S1M1I1M1D1M", "TAGCT", "IIIII", 60),
                (1024, "4M", "TTTT", "IIII", 60),
                (4, None, "AGGG", "IIII", 0),
            ]
        ):
            read = pysam.AlignedSegment()
            read.query_name = f"read{idx}"
            read.flag = flag
            read.reference_id = 0 if not flag & 4 else -1
            read.reference_start = 0 if not flag & 4 else -1
            read.mapping_quality = mq
            read.query_sequence = seq
            read.query_qualities = pysam.qualitystring_to_array(quality)
            read.cigarstring = cigar
            out.write(read)
    with closing(sqlite3.connect(":memory:")) as db:
        projection.project(db, 0, reference, tmp_path, alignment=path)
        path.unlink()
        reference.unlink()
        tracks.validate(db, tracks.TABLES)
        (report,) = tracks.summaries(db)
        assert report["state"] == "observed"
        assert report["primary_reads"] == 7 and report["aligned_reads"] == 5
        assert report["covered_positions"] == 4 and report["excluded_reads"] == 1
        (result,) = tracks.regions(db, "1", 1, 40, 10)
        a, b, c, d = result["observations"]
        assert a["insertion_starts"] == 1 and c["deleted_bases"] == 1
        assert b["base_counts_forward_reverse"] == {"C": [2, 0], "T": [0, 1]}
        assert b["q20_to_29_depth"] == 1 and b["low_or_unknown_mapping_quality"] == 2
        assert c["low_or_missing_base_quality_or_uncalled"] == 1
        assert d["q20_depth"] == 3
        missing = tracks.inspect(db, 0, "unmapped", 10)
        assert missing["examples"][0]["sequence"] == "AGGG"
        examples = tracks.inspect(db, 0, "1:1-4", 100)
        assert {r["reason"] for r in examples["examples"]} >= {
            "indel",
            "clipped",
            "low_mapping_quality",
        }
        db.execute("update agi_genome_blocks set payload=x'00'")
        with pytest.raises(ValueError, match="invalid_genome_payload"):
            tracks.validate(db, tracks.TABLES)


def test_placement_is_bound_to_the_complete_read_stream(
    reference, tmp_path, monkeypatch
):
    from contextlib import contextmanager

    @contextmanager
    def batches(*args):
        yield [b"read\t0\tchr1\t1\t60\t4=\t*\t0\t0\tACGT\tIIII\n"]

    monkeypatch.setattr(projection, "_batches", batches)
    monkeypatch.setattr(projection, "method", lambda: "minimap2_sr")
    with closing(sqlite3.connect(":memory:")) as db:
        with pytest.raises(ValueError, match="incomplete_projection_read_count"):
            projection.project(
                db, 0, reference, tmp_path, paths=["r1", "r2"], expected=1
            )
        assert tracks.summaries(db) == []


def test_batch_boundaries_saturation_and_reference_binding(tmp_path):
    import numpy as np

    ref = b"ACGT"
    engine = projection.engine
    rows, _, stats = engine.pack(
        b"read\t0\t1\t1\t20\t1=1X2=\t*\t0\t0\tATGT\tIIII\n" * 300,
        {"1": 4},
        bytearray(655360),
    )
    counts = np.zeros((16, 4), dtype=np.uint8)
    engine.accumulate(rows[0][2], ref, counts)
    assert stats[1] == 300
    assert list(counts[0]) == [255, 0, 255, 255] and counts[8, 1] == 255
    block = tracks.encode(1, "1", 1, ref, counts)
    assert np.array_equal(tracks.decode(*block)[1], counts)
    with pytest.raises(ValueError, match="invalid_genome_block"):
        tracks.decode(0, *block[1:])
    with pytest.raises(ValueError, match="invalid_projection_run"):
        engine.accumulate(rows[0][2][:-1], ref, counts)


def test_unavailable_native_reader_is_explicit(reference, tmp_path, monkeypatch):
    monkeypatch.setattr(projection, "engine", None)
    with closing(sqlite3.connect(":memory:")) as db:
        projection.project(db, 0, reference, tmp_path, paths=["r1", "r2"])
        (report,) = tracks.summaries(db)
        assert report["state"] == "missing_projection_engine"
        assert (
            json.loads(
                db.execute("select report from agi_genome_tracks").fetchone()[0]
            )["covered_positions"]
            == 0
        )
