"""The BWA-MEM2 launcher must have the executable variants from its pinned release."""

import hashlib
import io
import os
import tarfile
from dataclasses import replace
from unittest.mock import patch

import pytest

from genomi.active_genome_index.alignment import resolve_aligner_binary
from genomi.runtime.libraries import manager, registry

LIBRARY = "bwa-mem2-binary"
EXECUTABLES = ("bwa-mem2", "bwa-mem2.avx", "bwa-mem2.avx2", "bwa-mem2.avx512bw", "bwa-mem2.sse41", "bwa-mem2.sse42")


def _release(names):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:bz2") as archive:
        for name in (*names, "README.md"):
            member = tarfile.TarInfo(f"release/{name}")
            contents = name.encode("ascii")
            member.size = len(contents)
            archive.addfile(member, io.BytesIO(contents))
    return stream.getvalue()


def _install(monkeypatch, payload):
    spec = registry.get(LIBRARY)
    source = replace(spec.source, sha256=hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(manager, "_platform_skip_reason", lambda spec: None)
    monkeypatch.setattr(registry, "get", lambda identifier: replace(spec, source=source))

    def download(url, target, **kwargs):
        target.write_bytes(payload)
        return {}

    monkeypatch.setattr(manager.source_fetch, "download", download)
    return manager.refresh(LIBRARY)


def test_launcher_only_cache_is_repaired_and_a_later_missing_companion_is_detected(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path))
    binary = tmp_path / registry.get(LIBRARY).targets[0]
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"launcher")
    binary.chmod(0o755)
    (binary.parent / "manifest.json").write_text("{}")
    monkeypatch.setattr(manager, "_platform_skip_reason", lambda spec: None)
    assert manager.status(LIBRARY)["installed"] is False
    with patch("shutil.which", return_value="/system/bwa-mem2"):
        assert resolve_aligner_binary("bwa-mem2") == "/system/bwa-mem2"

    payload = _release(EXECUTABLES)
    assert _install(monkeypatch, payload)["status"] == "completed"
    assert resolve_aligner_binary("bwa-mem2") == str(binary)
    for name in EXECUTABLES:
        executable = binary.parent / name
        assert executable.read_bytes() == name.encode("ascii")
        assert os.access(executable, os.X_OK)
    assert manager.status(LIBRARY)["installed"]
    assert manager.refresh(LIBRARY)["status"] == "cached"

    companion = binary.with_name("bwa-mem2.avx2")
    companion.unlink()
    assert str(companion) in manager.status(LIBRARY)["missing_paths"]
    assert manager.refresh(LIBRARY)["status"] == "completed"
    assert companion.read_bytes() == b"bwa-mem2.avx2"


def test_incomplete_release_cannot_replace_the_current_launcher(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path))
    binary = tmp_path / registry.get(LIBRARY).targets[0]
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"previous")
    with pytest.raises(ValueError):
        _install(monkeypatch, _release(EXECUTABLES[:-1]))
    assert binary.read_bytes() == b"previous"
