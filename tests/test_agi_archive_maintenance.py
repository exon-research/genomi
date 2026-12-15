"""Cooperative archive registration and explicit, conservative reclamation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from genomi.active_genome_index import archive
from genomi.active_genome_index.archive.objects import Store
from genomi.active_genome_index.identity import source_content_sha256


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))


def _capture(tmp: Path, name="input", *, parent=None):
    path = tmp / name
    path.write_bytes(name.encode())
    return archive.capture([(path, source_content_sha256(path))], parent=parent)


def test_collect_conserves_every_registered_snapshot_and_shared_block(tmp_path):
    first = _capture(tmp_path)
    second = _capture(tmp_path, "extension", parent=first)
    third = _capture(tmp_path, "other")
    garbage = _capture(tmp_path, "unreferenced")
    refs = [second, third, third]
    shared = next(archive.iter_objects(first))[1]
    stale = [path for _, path in archive.iter_objects(garbage)] + [Store().path(first)]
    unrecognized = shared.parent / "unrelated"
    unrecognized.write_bytes(b"unmanaged")
    expected = sum(path.stat().st_size for path in stale)
    retained = (
        archive.audit(second)["stored_bytes"] + archive.audit(third)["stored_bytes"]
    )
    plan = archive.collect(lambda: refs)
    assert plan == {
        "status": "planned",
        "referenced_manifest_count": 2,
        "retained_object_count": 5,
        "retained_bytes": retained,
        "unreferenced_object_count": 3,
        "unreferenced_bytes": expected,
        "removed_object_count": 0,
        "removed_bytes": 0,
    }
    assert all(path.exists() for path in stale)
    actual = archive.collect(lambda: refs, dry_run=False)
    assert actual == dict(
        plan, status="collected", removed_object_count=3, removed_bytes=expected
    )
    assert all(not path.exists() for path in stale)
    assert unrecognized.read_bytes() == b"unmanaged"
    assert shared.is_file()
    assert archive.audit(second)["source_count"] == 2
    assert archive.audit(third)["source_count"] == 1
    assert archive.collect(lambda: refs)["unreferenced_object_count"] == 0


@pytest.mark.parametrize("broken", ["registry", "missing", "live", "orphan", "symlink"])
def test_failed_inventory_prevents_any_removal(tmp_path, broken):
    live = _capture(tmp_path, "live")
    orphan = _capture(tmp_path, "orphan")
    stale = _capture(tmp_path, "stale")
    intact = [path for _, path in archive.iter_objects(stale)]

    def references():
        if broken == "registry":
            raise OSError("private registry path")
        return ["0" * 64 if broken == "missing" else live]

    if broken in {"live", "orphan"}:
        obj = next(archive.iter_objects(live if broken == "live" else orphan))[1]
        obj.chmod(0o600)
        obj.write_bytes(b"corrupt")
    if broken == "symlink":
        target = Store().path("0" * 64)
        target.parent.mkdir(exist_ok=True)
        target.symlink_to(intact[0])
    with pytest.raises(archive.ArchiveError):
        archive.collect(references, dry_run=False)
    assert all(path.is_file() for path in intact)
    assert archive.audit(stale)["status"] == "verified"


def test_registration_lease_survives_nested_capture_until_registry_commit(tmp_path):
    started = threading.Event()
    called = threading.Event()
    registered = []

    def references():
        called.set()
        return registered

    def cleanup():
        started.set()
        return archive.collect(references, dry_run=False)

    with ThreadPoolExecutor(max_workers=2) as pool:
        with archive.ensure_lease():
            with archive.ensure_lease():
                key = _capture(tmp_path)
            other = pool.submit(cleanup)
            assert started.wait(timeout=10)
            assert not called.wait(timeout=0.2)
            with pytest.raises(archive.ArchiveError, match="lease_conflict"):
                archive.collect(references)
            registered.append(key)
        assert other.result(timeout=10)["removed_object_count"] == 0
    assert called.is_set()
    assert archive.audit(key)["status"] == "verified"


def test_directory_lock_is_shared_across_processes():
    script = """
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(23)
finally:
    os.close(fd)
"""
    with archive.ensure_lease():
        cmd = [sys.executable, "-c", script, str(Store().root)]
        assert subprocess.run(cmd, check=False).returncode == 23
    subprocess.run(cmd, check=True)


def test_identical_concurrent_writes_converge_without_staging_leaks(tmp_path):
    source = tmp_path / "input"
    source.write_bytes(b"concurrent" * 6554)
    selected = [(source, source_content_sha256(source))]
    barrier = threading.Barrier(8)

    def run(_):
        with archive.ensure_lease():
            barrier.wait(timeout=10)
            return archive.capture(selected)

    with ThreadPoolExecutor(max_workers=8) as pool:
        keys = set(pool.map(run, range(8)))
    assert len(keys) == 1
    assert archive.audit(next(iter(keys)))["chunk_count"] == 1
    assert len(list(Store().root.glob("*/*"))) == 2


@pytest.mark.parametrize("invalid", ["", b"", {}, None])
def test_invalid_registry_shapes_cannot_be_treated_as_empty(invalid, tmp_path):
    key = _capture(tmp_path)
    with pytest.raises(archive.ArchiveError):
        archive.collect(lambda: invalid, dry_run=False)
    assert archive.audit(key)["status"] == "verified"
