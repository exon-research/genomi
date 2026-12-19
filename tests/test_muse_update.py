"""Exercise the installed Muse updater against a local Git upstream."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
URL = "https://github.com/exon-research/genomi.git"


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def publish(upstream, text):
    (upstream / "release").write_text(text)
    git(upstream, "add", ".")
    git(upstream, "commit", "-qm", text)
    return git(upstream, "rev-parse", "HEAD")


@pytest.fixture
def muse(tmp_path, monkeypatch):
    home = tmp_path.resolve() / "Muse Home"
    repo = home / "genomi"
    skill = tmp_path.resolve() / "my skills/genomi"
    upstream = tmp_path.resolve() / "public"
    upstream.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "unrelated"))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{upstream.as_uri()}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", URL)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    git(upstream, "init", "-qb", "master")
    git(upstream, "config", "user.name", "Test")
    git(upstream, "config", "user.email", "test@example.com")
    (upstream / "scripts").mkdir()
    for path in (ROOT / "scripts").glob("*install*.py"):
        shutil.copyfile(path, upstream / "scripts" / path.name)
    shutil.copytree(ROOT / "integrations/muse", upstream / "integrations/muse",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "integrations/tailscale", upstream / "integrations/tailscale",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(ROOT / "SKILL.md", upstream / "SKILL.md")
    (upstream / ".gitignore").write_text("__pycache__/\n")
    publish(upstream, "initial")
    git(tmp_path, "clone", "-q", URL, str(repo))
    subprocess.run(
        [sys.executable, "scripts/install_for_agents.py", "--muse", "--host-skill-dir", str(skill.parent),
         "--genomi-home", str(home), "--libraries", "setup-only", "--response-profile", "patient",
         "--skip-package", "--force", "--pharmcat-version", "v2.15.5"],
        cwd=repo, check=True, timeout=90,
    )
    return repo, skill, upstream


def run(skill, *args, code=0):
    result = subprocess.run([sys.executable, "muse_update.py", *args], cwd=skill,
                            capture_output=True, text=True, timeout=90)
    assert result.returncode == code, (result.stdout, result.stderr)
    return json.loads(result.stdout) if result.stdout else None


def client(skill, body):
    return subprocess.run([sys.executable, "-c", "from muse_session import session\nwith session() as g:\n    " + body],
                          cwd=skill, check=True, capture_output=True, text=True, timeout=90)


def test_reminder_confirmation_and_reconnect(muse):
    repo, skill, upstream = muse
    first = git(repo, "rev-parse", "HEAD")
    settings = repo.parent / "muse-install.json"
    assert settings.stat().st_mode & 0o777 == 0o600
    saved = json.loads(settings.read_text())
    assert saved == {"libraries": "setup-only", "python": sys.executable, "skip_package": True,
                     "pharmcat_version": "v2.15.5", "installed_commit": first}
    second = publish(upstream, "second")
    reply = client(skill, "g.call('genomi.set_response_profile', profile='expert')")
    notice = next(json.loads(line)["genomi_muse_update"] for line in reply.stderr.splitlines()
                  if line.startswith('{"genomi_muse_update":'))
    assert notice["status"] == "update_available"
    assert notice["current_commit"] == first
    assert notice["latest_commit"] == second
    assert notice["libraries"] == "setup-only"
    assert second[:8] in notice["ask_user"]["question"]
    assert run(skill, "check", "--if-due") == {"status": "not_due"}
    assert run(skill, "check") == notice
    (repo.parent / ".muse-update-check").write_text("1")
    assert run(skill, "check", "--if-due") == notice
    apply = ["apply", "--current", first, "--target", second]
    run(skill, *apply, code=2)
    assert git(repo, "rev-parse", "HEAD") == first
    assert run(skill, *apply, "--confirmed-by-user") == {
        "status": "updated", "installed_commit": second, "libraries": "setup-only",
    }
    assert json.loads(settings.read_text()) == {**saved, "installed_commit": second}
    assert run(skill, "check")["status"] == "up_to_date"
    assert run(skill, *apply, "--confirmed-by-user", code=1)["status"] == "confirmation_expired"
    client(skill, "assert g.call('genomi.describe_context')['active_response_profile']['id'] == 'expert'")


def test_checkout_guards_and_interrupted_setup(muse):
    repo, skill, upstream = muse
    first = git(repo, "rev-parse", "HEAD")
    second = publish(upstream, "second")
    apply = ["apply", "--confirmed-by-user", "--current", first, "--target"]
    (repo / "release").write_text("my edits")
    assert run(skill, *apply, second, code=1)["status"] == "local_changes"
    (repo / "release").write_text("initial")
    git(repo, "checkout", "-qb", "local")
    assert run(skill, *apply, second, code=1)["status"] == "unsupported_checkout"
    git(repo, "checkout", "-q", "master")
    git(repo, "remote", "set-url", "origin", "https://example.org/other")
    assert run(skill, "check", code=1)["status"] == "unsupported_checkout"
    git(repo, "remote", "set-url", "origin", URL)
    installer = upstream / "scripts/install_for_agents.py"
    original = installer.read_bytes()
    installer.write_text("raise SystemExit(1)\n")
    third = publish(upstream, "third")
    assert run(skill, *apply, second, code=1)["status"] == "confirmation_expired"
    assert git(repo, "rev-parse", "HEAD") == first
    assert run(skill, *apply, third, code=1)["status"] == "setup_incomplete"
    assert run(skill, "check")["status"] == "setup_incomplete"
    installer.write_bytes(original)
    fourth = publish(upstream, "fourth")
    assert run(skill, "apply", "--confirmed-by-user", "--current", third, "--target", fourth)["status"] == "updated"
    upstream.rename(upstream.with_name("offline"))
    assert run(skill, "check", code=1)["status"] == "unavailable"
    (repo.parent / ".muse-update-check").write_text("1")
    client(skill, "assert g.call('genomi.describe_context')['active_response_profile']['id'] == 'patient'")


def test_custom_library_selection_survives_update(muse):
    repo, skill, upstream = muse
    libraries = "gnomad,ensembl-variation"
    subprocess.run(
        [sys.executable, "scripts/install_for_agents.py", "--muse", "--host-skill-dir", str(skill.parent),
         "--genomi-home", str(repo.parent), "--libraries", libraries, "--skip-package"],
        cwd=repo, check=True, timeout=90,
    )
    latest = publish(upstream, "custom selection")
    check = run(skill, "check")
    assert check["libraries"] == libraries
    run(skill, "apply", "--confirmed-by-user", "--current", check["current_commit"], "--target", latest)
    assert run(skill, "check")["libraries"] == libraries
