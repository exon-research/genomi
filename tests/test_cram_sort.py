"""Exercise bounded FASTQ import with real local alignment tools."""
import random
import shutil
import sys

import pytest

from genomi.active_genome_index import alignment, cram_sort
from genomi.active_genome_index.alignment_depth import iter_depth_tiles
from genomi.active_genome_index.source_intake.read_identity import alignment_signature, validate_fastq_pair, same_reads


def test_encoder_budget_failure_leaves_no_partial_output(tmp_path):
    with pytest.raises(cram_sort.SpaceLimit) as error:
        cram_sort._run([sys.executable, "-c", "print('x'*8192)"], tmp_path / "read.cram", 1024)
    assert error.value.details["input_bytes"] == 1024
    assert list(tmp_path.iterdir()) == []


def test_encoder_exit_checked_after_last_write(tmp_path):
    with pytest.raises(ValueError, match="alignment_subprocess_failed"):
        cram_sort._run([sys.executable, "-c", "print('incomplete');raise SystemExit(1)"],
                       tmp_path / "broken.cram", 8192)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(not all(shutil.which(t) for t in ("samtools", "minimap2")), reason="local aligners")
def test_compact_sort_depth_pair_identity_and_checkpoint(tmp_path, monkeypatch):
    seq = "".join(random.Random(1729).choices("ACGT", k=12000))
    ref = tmp_path / "local.fa"
    ref.write_text(f">1\n{seq}\n")
    left, right = tmp_path / "lane.1.fq", tmp_path / "lane.2.fq"
    for key, path in enumerate((left, right), 1):
        with path.open("w") as out:
            for i in range(2000):
                start = 500 + i % 200
                read = seq[start:start+150] if key == 1 else seq[start+200:start+350][::-1].translate(
                    str.maketrans("ACGT", "TGCA"))
                out.write(f"@r{i}/{key}\n{read}\n+\n" + "I" * 150 + "\n")
    monkeypatch.setattr(alignment, "_COMPACT_SORT_THRESHOLD", 1)
    monkeypatch.setattr(cram_sort, "_BATCH", 350000)
    monkeypatch.setattr(cram_sort, "_FAN_IN", 2)
    def build():
        return alignment.align_fastq_to_bam(left, right, ref, tmp_path / "sorted.bam")
    result = build()
    assert result["sorted_runs"] >= 3
    assert result["alignment_peak_bytes"] <= left.stat().st_size + right.stat().st_size
    target = tmp_path / "sorted.cram"
    assert same_reads(alignment_signature(target, ref), validate_fastq_pair(left, right).signature())
    assert sum((end - pos + 1) * d for _, pos, end, d in iter_depth_tiles(target, ref)) == 600000
    assert build()["status"] == "cached"
    target.write_bytes(b"corrupt")
    assert build()["status"] == "completed"


def test_workspace_counts_resumed_files_and_prevents_publication(tmp_path):
    from genomi.active_genome_index.import_space import ImportSpace, finish_workspace, remaining

    parent = tmp_path / "original"
    parent.write_bytes(b"parent")
    checkpoints = tmp_path / "partitions"
    checkpoints.mkdir()
    (checkpoints / "reads.cram").write_bytes(b"1234")
    with pytest.raises(cram_sort.SpaceLimit):
        with ImportSpace(tmp_path, 10, cap=True):
            assert remaining(100) == 6
            (tmp_path / "output").write_bytes(b"1234567")
            finish_workspace()
    assert parent.read_bytes() == b"parent"
    assert remaining(100) == 100


def test_workspace_retains_high_water_mark_after_cleanup(tmp_path):
    from genomi.active_genome_index.import_space import ImportSpace

    with ImportSpace(tmp_path, 1024) as space:
        run = tmp_path / "sort-run"
        run.write_bytes(b"12345")
        assert space.measure() == 5
        run.unlink()
        assert space.finish() == 5
