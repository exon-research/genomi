"""Lossless archive coverage using only generated public test fixtures."""

from __future__ import annotations

import gzip
from pathlib import Path
import random
import shutil
import stat

import pytest

from genomi.active_genome_index import archive
from genomi.active_genome_index.archive.objects import CHUNK_BYTES
from genomi.active_genome_index.identity import source_content_sha256
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.active_genome_index.source_intake import detect_source, parse_source
from genomi.active_genome_index.source_intake.multi_alignment import (
    iter_depth_tiles,
    validate_fastq_pair,
)
from tests.support.active_genome_index.contract_fixtures import (
    ActiveGenomeIndexContractFixtureMixin,
)
from tests.test_multi_alignment import alignments, prepare

_FIXTURES = ActiveGenomeIndexContractFixtureMixin()
_CASES = _FIXTURES._source_cases() + [
    ("fastq_zip", "fastq", _FIXTURES._write_fastq_zip_sources),
    ("fastq_tar", "fastq", _FIXTURES._write_fastq_tar_sources),
    ("cram_zip", "cram", _FIXTURES._write_cram_zip_source),
    ("cram_tar", "cram", _FIXTURES._write_cram_tar_source),
    ("bam_zip", "bam", _FIXTURES._write_bam_zip_source),
    ("bam_tar", "bam", _FIXTURES._write_bam_tar_source),
]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)


def _inputs(*paths: Path):
    return [(path, source_content_sha256(path)) for path in paths]


@pytest.mark.parametrize("case,fmt,write", _CASES, ids=[case for case, _, _ in _CASES])
def test_every_source_round_trips_without_original(case, fmt, write, tmp_path):
    path = write(tmp_path / "source")
    if path.is_dir():
        (path / "a" / "b").mkdir(parents=True)
        (path / "a" / "empty").touch()
        (path / "a-").write_bytes(b"test order")
    source = _inputs(path)
    digest = source[0][1]
    manifest = archive.capture(source)
    assert _inputs(path) == source
    assert archive.audit(manifest)["source_digests"] == [digest]
    if path.is_dir():
        shutil.rmtree(path)
        with pytest.raises(archive.ArchiveError, match="directory_requires_restore"):
            list(archive.iter_bytes(manifest, digest))
    else:
        expected = path.read_bytes()
        path.unlink()
        assert b"".join(archive.iter_bytes(manifest, digest)) == expected
    recovered = archive.restore(manifest, tmp_path / "out")[digest]
    assert recovered.name == path.name
    assert source_content_sha256(recovered) == digest
    assert detect_source(recovered).source_format == fmt
    if case == "genome":
        assert (recovered / "a" / "b").is_dir()
        result = parse_source(recovered, genome_build="GRCh37")
        agi = open_reader(
            result["outputs"]["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE
        )
        assert len(agi.query_region("1", 1, 500)) == 4


def test_alignment_and_reference_restore_together_for_offline_queries(tmp_path):
    reference, bam, cram = alignments(tmp_path)
    sources = _inputs(reference, bam, cram)
    manifest = archive.capture(sources)
    for path, _ in sources:
        path.unlink()
    recovered = archive.restore(manifest, tmp_path / "out")
    reference, bam, cram = [recovered[key] for _, key in sources]
    for path in [bam, cram]:
        result, _, sample = prepare(path, reference, tmp_path / path.stem)
        assert sample == "synthetic"
        assert list(iter_depth_tiles(result, reference)) == [("1", 11, 40, 1), ("1", 101, 120, 24)]


@pytest.mark.parametrize("compression", [True, False])
def test_same_names_keep_fastq_mates_together_across_extensions(tmp_path, compression):
    pairs = []
    for lane in ("first", "second"):
        folder = tmp_path / lane
        folder.mkdir()
        pair = []
        for i in (1, 2):
            path = folder / (f"lane.{i}.fq.gz" if compression else f"lane.{i}.fq")
            record = f"@{lane}/{i}\nACGT\n+\nIIII\n".encode()
            path.write_bytes(gzip.compress(record) if compression else record)
            pair.append(path)
        pairs.append(_inputs(*pair))
    first = archive.capture(pairs[0])
    second = archive.capture(pairs[1], parent=first)
    assert archive.capture(pairs[1][::-1], parent=second) == second
    restored = archive.restore(second, tmp_path / "out")
    for lane, sources in zip(("first", "second"), pairs):
        left, right = [restored[key] for _, key in sources]
        assert left.parent == right.parent
        assert validate_fastq_pair(left, right).count == 2
        for i, path in enumerate((left, right), 1):
            raw = gzip.decompress(path.read_bytes()) if compression else path.read_bytes()
            assert raw == f"@{lane}/{i}\nACGT\n+\nIIII\n".encode()
    subset = [key for _, key in pairs[1]]
    selected = archive.capture([], parent=second, parent_digests=subset)
    assert archive.audit(selected)["source_digests"] == subset
    assert set(archive.restore(second, tmp_path / "selected", digests=subset)) == set(
        subset
    )


def test_incremental_capture_reuses_unchanged_blocks_without_losing_aliases(tmp_path):
    left, right, alias = (
        tmp_path / name for name in ("1.fq.gz", "2.fq.gz", "alias.fq.gz")
    )
    common = random.Random(41).randbytes(CHUNK_BYTES)
    left.write_bytes(common + b"one")
    right.write_bytes(common + b"two")
    alias.write_bytes(left.read_bytes())
    parent = archive.capture(_inputs(left))
    original = dict(archive.iter_objects(parent))
    current = archive.capture(_inputs(right, alias), parent=parent)
    updated = dict(archive.iter_objects(current))
    shared = original.keys() & updated.keys()
    assert len(shared) == 2
    assert sum(updated[k].stat().st_size for k in updated.keys() - shared) < 4096
    stats = archive.audit(current)
    assert stats["status"] == "verified"
    assert stats["chunk_count"] == 3
    assert stats["logical_bytes"] == (CHUNK_BYTES + 3) * 3
    assert stats["stored_bytes"] == sum(
        path.stat().st_size for path in updated.values()
    )
    assert archive.capture(_inputs(left, alias, right)) == current
    restored = tmp_path / "out"
    archive.restore(current, restored)
    for path in (left, right, alias):
        target = restored / path.name
        assert target.read_bytes() == path.read_bytes()
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(restored.stat().st_mode) == 0o700
    for key, path in updated.items():
        assert key == f"{path.name[:2]}/{path.name}"
        assert stat.S_IMODE(path.stat().st_mode) == 0o400
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_isolated_import_verifies_then_recovers_with_new_home(tmp_path, monkeypatch):
    source = tmp_path / "input"
    source.write_bytes(b"private payload")
    manifest = archive.capture(_inputs(source))
    expected = archive.audit(manifest)
    isolated = tmp_path / "backup"
    for relative, path in archive.iter_objects(manifest):
        target = isolated / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "new"))
    assert archive.audit(manifest, root=isolated) == expected
    archive.import_objects(manifest, isolated)
    archive.import_objects(manifest, isolated)
    shutil.rmtree(isolated)
    assert archive.audit(manifest) == expected
    assert (
        archive.restore(manifest, tmp_path / "recovered")[
            expected["source_digests"][0]
        ].read_bytes()
        == source.read_bytes()
    )


def test_independent_directory_aliases_keep_unhashed_empty_directories(tmp_path):
    left = _FIXTURES._write_genome_bundle_source(tmp_path / "source")
    right = tmp_path / "other" / left.name
    shutil.copytree(left, right)
    (right / "empty").mkdir()
    assert source_content_sha256(left) == source_content_sha256(right)
    key = archive.capture(_inputs(left, right))
    assert archive.audit(key)["source_count"] == 2
    destination = tmp_path / "recovered"
    archive.restore(key, destination)
    roots = list(destination.glob(f"*/{left.name}"))
    assert len(roots) == 2
    assert sum((path / "empty").is_dir() for path in roots) == 1
