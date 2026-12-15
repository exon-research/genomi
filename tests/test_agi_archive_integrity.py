"""Errors must be private, fail closed, and never publish partial recovery."""

from __future__ import annotations

import errno
import json
import os
import shutil

import pytest

from genomi.active_genome_index import archive
from genomi.active_genome_index.archive import recovery
from genomi.active_genome_index.archive.objects import (
    BLOCK,
    CHUNK_BYTES,
    MANIFEST,
    Store,
    decoded,
    encoded,
)
from genomi.active_genome_index.identity import source_content_sha256
from genomi.runtime.context import original_moves


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))


@pytest.fixture
def selected(tmp_path):
    path = tmp_path / "sensitive-name.vcf.gz"
    path.write_bytes(b"example")
    return path, source_content_sha256(path)


def _mutate(path, content):
    path.chmod(0o600)
    path.write_bytes(content)


def _forged(manifest, modify):
    store = Store()
    doc = json.loads(decoded(MANIFEST, store.read(manifest, manifest=True), 65536))
    modify(doc[0])
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii")
    return store.put(encoded(MANIFEST, raw))


def test_preflight_rejects_wrong_digest_without_committing_blocks(selected):
    with pytest.raises(archive.ArchiveError) as exc:
        archive.capture([(selected[0], "0" * 64)])
    assert str(exc.value) == exc.value.code == "agi_archive_source_digest_mismatch"
    assert list(Store().root.iterdir()) == []
    with pytest.raises(archive.ArchiveError, match="invalid_digest"):
        archive.audit("../malformed")
    with pytest.raises(archive.ArchiveError, match="empty"):
        archive.capture([])
    with pytest.raises(archive.ArchiveError, match="unknown_source"):
        archive.capture([], parent_digests=[selected[1]])


def test_mutation_during_read_invalidates_capture(selected, monkeypatch):
    put = Store.put

    def change(self, data):
        result = put(self, data)
        selected[0].write_bytes(b"changed")
        return result

    monkeypatch.setattr(Store, "put", change)
    with pytest.raises(archive.ArchiveError, match="file_changed"):
        archive.capture([selected])


def test_interrupted_capture_reuses_durable_chunks_and_preserves_original(
    tmp_path, monkeypatch
):
    path = tmp_path / "pair.1.fq.gz"
    path.write_bytes(b"a" * CHUNK_BYTES + b"different")
    digest = source_content_sha256(path)
    put = Store.put
    published = []

    def fail(self, data):
        if published:
            raise OSError(errno.ENOSPC, str(path))
        key = put(self, data)
        published.append((self.path(key), self.path(key).stat().st_ino))
        return key

    with monkeypatch.context() as patch:
        patch.setattr(Store, "put", fail)
        with pytest.raises(archive.ArchiveError) as exc:
            archive.capture([(path, digest)])
        assert str(exc.value) == "agi_archive_insufficient_space"
    assert list(Store().root.glob("*/*")) == [published[0][0]]
    manifest = archive.capture([(path, digest)])
    assert published[0][0].stat().st_ino == published[0][1]
    assert source_content_sha256(path) == digest
    assert archive.audit(manifest)["source_digests"] == [digest]


def test_private_write_failure_cleans_pending_file(selected, monkeypatch):
    def fail(*args):
        raise OSError("private name")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail)
        with pytest.raises(archive.ArchiveError) as exc:
            archive.capture([selected])
        assert str(exc.value) == "agi_archive_storage_unavailable"
    assert list(Store().root.glob("*/*")) == []
    assert archive.audit(archive.capture([selected]))["status"] == "verified"


@pytest.mark.parametrize("object_index", [0, -1])
def test_tampered_objects_refuse_audit_extension_reimport_and_restore(
    selected, tmp_path, object_index
):
    manifest = archive.capture([selected])
    objects = list(archive.iter_objects(manifest))
    target = objects[object_index][1]
    _mutate(target, b"x" * target.stat().st_size)
    if not object_index:
        assert archive.audit(manifest, deep=False)["status"] == "metadata_checked"
    destination = tmp_path / "recovery"
    for operation in [
        lambda: archive.audit(manifest),
        lambda: archive.capture([], parent=manifest),
        lambda: archive.capture([selected]),
        lambda: archive.restore(manifest, destination),
    ]:
        with pytest.raises(archive.ArchiveError, match="object_digest_mismatch"):
            operation()
    assert not destination.exists()
    assert list(tmp_path.glob(".agi-restore-*")) == []
    target.unlink()
    with pytest.raises(archive.ArchiveError, match="missing_object"):
        archive.audit(manifest, deep=False)


def test_targeted_recovery_never_needs_unrelated_damaged_data(tmp_path, selected):
    path = tmp_path / "z"
    path.write_bytes(b"different")
    manifest = archive.capture([selected, (path, source_content_sha256(path))])
    list(archive.iter_objects(manifest))[1][1].unlink()
    with pytest.raises(archive.ArchiveError, match="missing_object"):
        archive.audit(manifest)
    result = archive.restore(manifest, tmp_path / "partial", digests=[selected[1]])
    assert [p.read_bytes() for p in result.values()] == [selected[0].read_bytes()]
    retained = archive.capture([], parent=manifest, parent_digests=[selected[1]])
    assert archive.audit(retained)["source_count"] == 1
    with pytest.raises(archive.ArchiveError, match="unknown_source"):
        archive.restore(manifest, tmp_path / "other", digests=["1" * 64])


@pytest.mark.parametrize(
    "name", ["../escape", "/", "./key", "..", "a/b", r"a\b", "C:foo", "\0"]
)
def test_unsafe_names_cannot_escape_staging(selected, tmp_path, name):
    key = _forged(archive.capture([selected]), lambda entry: entry.update(name=name))
    with pytest.raises(archive.ArchiveError, match="unsafe_path"):
        archive.restore(key, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_source_checksum_and_exact_decompression_size_bind_manifest(selected, tmp_path):
    manifest = archive.capture([selected])
    key = _forged(manifest, lambda entry: entry.update(sha256="0" * 64))
    with pytest.raises(archive.ArchiveError, match="source_digest_mismatch"):
        archive.restore(key, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    with pytest.raises(archive.ArchiveError, match="source_digest_mismatch"):
        list(archive.iter_bytes(key, "0" * 64))
    for length in [1, 8]:
        key = _forged(manifest, lambda entry: entry["files"][0].update(size=length))
        with pytest.raises(archive.ArchiveError, match="invalid_object"):
            archive.audit(key)
    for data in [
        encoded(BLOCK, b"z" * CHUNK_BYTES),
        encoded(BLOCK, b"example") + b"trailing bytes",
        encoded(BLOCK, b"example")[:-1],
    ]:
        obj = Store().put(data)
        key = _forged(manifest, lambda entry: entry["files"][0].update(chunks=[obj]))
        with pytest.raises(archive.ArchiveError, match="invalid_object"):
            archive.audit(key)


@pytest.mark.parametrize(
    "action", ["source", "bundle", "target", "shard", "object", "home"]
)
def test_refuse_symlinks_at_every_boundary(tmp_path, selected, action, monkeypatch):
    manifest = archive.capture([selected])
    link = tmp_path / "link"
    link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(archive.ArchiveError, match="unsafe_path"):
        if action == "source":
            archive.capture([(link / selected[0].name, selected[1])])
        elif action == "bundle":
            bundle = tmp_path / "input.genome"
            bundle.mkdir()
            for name in ["schema.json", "manifest.json", "variants.parquet"]:
                (bundle / name).touch()
            (bundle / "unsafe").symlink_to(selected[0])
            archive.capture([(bundle, source_content_sha256(bundle))])
        elif action == "target":
            archive.restore(manifest, link / "out")
        elif action == "home":
            monkeypatch.setenv("GENOMI_HOME", str(link / "home"))
            archive.audit(manifest)
        else:
            obj = next(archive.iter_objects(manifest))[1]
            target = obj if action == "object" else obj.parent
            moved = tmp_path / "other"
            target.rename(moved)
            target.symlink_to(moved)
            archive.audit(manifest)


def test_never_replace_destination_even_in_rename_race(selected, tmp_path, monkeypatch):
    manifest = archive.capture([selected])
    path = tmp_path / "out"
    rename = original_moves.rename_exclusive

    def race(staged, destination):
        destination.mkdir()
        rename(staged, destination)

    monkeypatch.setattr(original_moves, "rename_exclusive", race)
    for _ in range(2):
        with pytest.raises(archive.ArchiveError, match="destination_occupied"):
            archive.restore(manifest, path)
        assert list(path.iterdir()) == []


def test_restore_checks_persisted_bytes_before_publication(
    selected, tmp_path, monkeypatch
):
    manifest = archive.capture([selected])
    monkeypatch.setattr(recovery, "source_content_sha256", lambda _: "1" * 64)
    with pytest.raises(archive.ArchiveError, match="restore_digest_mismatch"):
        archive.restore(manifest, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_isolated_import_checks_all_objects_before_local_publication(
    tmp_path, selected, monkeypatch
):
    manifest = archive.capture([selected])
    backup = tmp_path / "isolated"
    for relative, local in archive.iter_objects(manifest):
        dest = backup / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local, dest)
    next(archive.iter_objects(manifest, root=backup))[1].write_bytes(b"broken")
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "other-home"))
    with pytest.raises(archive.ArchiveError, match="object_digest_mismatch"):
        archive.import_objects(manifest, backup)
    assert list(Store().root.iterdir()) == []


def test_untrusted_manifest_rejects_noncanonical_paths_and_bad_chunk_counts(selected):
    original = archive.capture([selected])
    for change in [
        lambda entry: entry.update(group=2),
        lambda entry: entry.update(group=True),
        lambda entry: entry.update(files=[]),
        lambda entry: entry.update(directories=["one", "ONE"]),
        lambda entry: entry["files"][0].update(relative="missing/directory"),
        lambda entry: entry["files"][0].update(chunks=[]),
    ]:
        key = _forged(original, change)
        with pytest.raises(archive.ArchiveError, match="invalid_manifest"):
            archive.audit(key)
