"""End-to-end streaming projection fixtures. No private data or network required."""

from contextlib import closing
import sqlite3

import pysam
import pytest

from genomi.active_genome_index import genome_tracks as tracks
from genomi.active_genome_index.source_intake import projection


_native_packing = pytest.mark.skipif(
    projection.engine is None, reason="direct calls to the optional _genome_runs packing extension"
)


def _check_unavailable(db, state):
    tracks.validate(db, tracks.TABLES)
    report, = tracks.summaries(db)
    assert report["state"] == state
    assert report["covered_positions"] == report["exceptional_examples"] == 0
    assert tracks.regions(db, "1", 1, 40, 10) == []
    assert tracks.inspect(db, 0, "1:1-4", 10) is None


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
        if projection.engine is None:
            _check_unavailable(db, "missing_projection_engine")
            return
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
    with closing(sqlite3.connect(":memory:")) as db:
        if projection.engine is None:
            projection.project(db, 0, reference, tmp_path, paths=["r1", "r2"], expected=1)
            _check_unavailable(db, "missing_projection_engine")
            return
        monkeypatch.setattr(projection, "method", lambda: "minimap2_sr")
        with pytest.raises(ValueError, match="incomplete_projection_read_count"):
            projection.project(
                db, 0, reference, tmp_path, paths=["r1", "r2"], expected=1
            )
        assert tracks.summaries(db) == []


@_native_packing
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
        _check_unavailable(db, "missing_projection_engine")


def test_paired_projection_matches_reference_in_both_directions(tmp_path):
    import random
    from genomi.active_genome_index.paired_windows import reverse

    rng = random.Random(104)
    seq = "".join(rng.choices("ACGT", k=8192))
    ref = tmp_path / "ref.fasta"
    ref.write_text(">chr1\n" + seq + "\n")
    pysam.faidx(str(ref))
    pair = [tmp_path / "pair.1.fq", tmp_path / "pair.2.fq"]
    bases = [seq[100:250], reverse(seq[200:350].encode()).decode()]
    for i, (file, read) in enumerate(zip(pair, bases, strict=True), 1):
        file.write_text(f"@synthetic/{i}\n{read}\n+\n{'I' * 150}\n")
    with closing(sqlite3.connect(":memory:")) as db:
        projection.project(db, 0, ref, tmp_path, paths=pair, expected=1)
        for f in [*pair, ref]:
            f.unlink()
        if projection.method() != "minimap2_sr":
            _check_unavailable(db, projection.method())
            return
        tracks.validate(db, tracks.TABLES)
        (report,) = tracks.summaries(db)
        assert report["method"] == "minimap2_sr" and report["primary_reads"] == 2
        assert report["covered_positions"] == 250
        (row,) = tracks.regions(db, "1", 215, 215, 1)
        assert row["observations"][0]["base_counts_forward_reverse"] == {
            seq[214]: [1, 1]
        }


@_native_packing
@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 7, 100, 151, 255])
def test_exact_match_packing_preserves_all_quality_bands(n):
    import numpy as np

    seq = ("ACGT" * 64)[:n]
    qual = ("I5!I!5I" * 40)[:n]

    def projection_for(op):
        data = f"id\t16\tchr1\t1\t60\t{n}{op}\t*\t0\t0\t{seq}\t{qual}\n".encode()
        bins, _, _ = projection.engine.pack(data, {"chr1": n}, bytearray(655360))
        m = np.zeros((16, n), dtype=np.uint8)
        projection.engine.accumulate(bins[0][2], seq.encode(), m)
        return m

    projected = projection_for("=")
    assert projected[1].sum() == n - qual.count("!")
    assert projected[11].sum() == qual.count("5")
    assert projected[12].sum() == qual.count("!")
    assert np.array_equal(projected, projection_for("M"))
