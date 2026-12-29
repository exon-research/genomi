"""Synthetic archive members exercise bounded staging without requiring an aligner."""

import gzip
import zipfile

import pytest

from genomi.active_genome_index.import_space import ImportSpace, SpaceLimit
from genomi.active_genome_index.source_intake import detect_source
from genomi.active_genome_index.source_intake.read_identity import validate_fastq_pair
from genomi.active_genome_index.source_intake.sequencing import (
    _materialize_bam_intake_if_needed,
    _resolve_fastq_pair,
)
from tests.test_multi_alignment import alignments


def _pair_archive(tmp_path, compressed, directory="data"):
    archive = tmp_path / "paired.zip"
    data = []
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for index in (1, 2):
            record = f"@name/{index}\n{'ACGT' * 100}\n+\n{'I' * 400}\n".encode()
            payload = gzip.compress(record, mtime=123) if compressed else record
            z.writestr(f"{directory}/pair_{index}.fq" + (".gz" if compressed else ""), payload)
            data.append(payload)
    return archive, data


@pytest.mark.parametrize("compressed", [True, False])
@pytest.mark.parametrize("directory", ["data", "./reads"])
def test_fastq_staged_compressed_and_readable(tmp_path, compressed, directory):
    archive, data = _pair_archive(tmp_path, compressed, directory)
    work = tmp_path / "work"
    outputs = _resolve_fastq_pair(archive, detection=detect_source(archive), work_dir=work, force=True)
    assert validate_fastq_pair(*outputs).count == 2
    for path, payload in zip(outputs, data, strict=True):
        value = path.read_bytes() if compressed else gzip.decompress(path.read_bytes())
        assert value == payload
    assert sum(p.stat().st_size for p in outputs) <= archive.stat().st_size


def test_second_mate_over_limit_rolls_back_both_staged_files(tmp_path):
    archive, data = _pair_archive(tmp_path, True)
    work = tmp_path / "work"
    work.mkdir()
    original = archive.read_bytes()
    with pytest.raises(SpaceLimit) as blocked, ImportSpace(work, len(data[0]) + 1, cap=True):
        _resolve_fastq_pair(archive, detection=detect_source(archive), work_dir=work, force=True)
    assert blocked.value.details["workspace_bytes"] == len(data[0])
    assert [p for p in work.rglob("*") if p.is_file()] == []
    assert archive.read_bytes() == original


@pytest.mark.parametrize("fmt", ["bam", "cram"])
def test_alignment_archive_budget_preserves_prior_stage_on_error(tmp_path, fmt):
    _, bam, cram = alignments(tmp_path)
    original = bam if fmt == "bam" else cram
    archive = tmp_path / "aligned.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.write(original, f"run/reads.{fmt}")
    work = tmp_path / "work"
    detected = detect_source(archive)
    staged = _materialize_bam_intake_if_needed(archive, detection=detected, work_dir=work, force=True)
    with pytest.raises(SpaceLimit), ImportSpace(work, 1, cap=True):
        _materialize_bam_intake_if_needed(archive, detection=detected, work_dir=work, force=True)
    assert [p for p in work.rglob("*") if p.is_file()] == [staged]
    assert staged.read_bytes() == original.read_bytes()
