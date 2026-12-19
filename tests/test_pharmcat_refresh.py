"""Exercise PharmCAT release discovery and publication without network access."""

import io
from pathlib import Path
import urllib.error
import zipfile

import pytest

from genomi.runtime.libraries import manager


RELEASES = "https://github.com/PharmGKB/PharmCAT/releases"


def _jar():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", "Main-Class: Test\n")
    data.seek(0)
    data.headers = {}
    return data


def test_latest_release_downloads_once_and_respects_explicit_tag(tmp_path, monkeypatch):
    requests = []

    def open_release(request, timeout):
        requests.append((request.get_method(), request.full_url))
        if request.full_url == RELEASES + "/latest":
            reply = io.BytesIO()
            reply.geturl = lambda: RELEASES + "/tag/v3.5.1"
            return reply
        return _jar()

    monkeypatch.setattr("urllib.request.urlopen", open_release)
    prior = manager.refresh("pharmcat", root=tmp_path, pharmcat_version="v3.4.0")
    assert prior["pharmcat_version"] == "v3.4.0"
    current = manager.refresh("pharmcat", root=tmp_path)
    assert current["status"] == "updated"
    assert current["pharmcat_version"] == "v3.5.1"
    assert manager.refresh("pharmcat", root=tmp_path)["status"] == "up_to_date"
    assert requests == [
        ("GET", RELEASES + "/download/v3.4.0/pharmcat-3.4.0-all.jar"),
        ("HEAD", RELEASES + "/latest"),
        ("GET", RELEASES + "/download/v3.5.1/pharmcat-3.5.1-all.jar"),
        ("HEAD", RELEASES + "/latest"),
    ]


def test_bad_download_and_failed_lookup_keep_the_installed_jar(tmp_path, monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: _jar())
    prior = manager.refresh("pharmcat", root=tmp_path, pharmcat_version="v3.4.0")
    output = Path(prior["output"])
    saved = output.read_bytes()
    invalid = io.BytesIO(b"error page")
    invalid.headers = {}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: invalid)
    with pytest.raises(ValueError, match="Invalid executable JAR"):
        manager.refresh("pharmcat", root=tmp_path, pharmcat_version="v3.5.1")

    def unavailable(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 503, "unavailable", {}, None)

    monkeypatch.setattr("urllib.request.urlopen", unavailable)
    cached = manager.refresh("pharmcat", root=tmp_path)
    assert cached["status"] == "cached"
    assert cached["pharmcat_version"] == "v3.4.0"
    assert cached["source_status"]["http_status"] == 503
    assert output.read_bytes() == saved


def test_rejects_unrelated_release_redirect(tmp_path, monkeypatch):
    reply = io.BytesIO()
    reply.geturl = lambda: "https://github.com/other/project/releases/tag/v3.5.1"
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: reply)
    with pytest.raises(ValueError, match="Unexpected PharmCAT release URL"):
        manager.refresh("pharmcat", root=tmp_path)
