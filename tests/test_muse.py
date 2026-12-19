"""Public skill discovery and an install into an isolated synthetic Muse home."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from scripts.build_poppy import artifacts
from tests.test_multi_intake import vcf

ROOT = Path(__file__).resolve().parents[1]


def test_poppy_discovery_reaches_digest_bound_installer():
    tree = artifacts()

    def fetch(url):
        parsed = urlsplit(url)
        assert (parsed.scheme, parsed.netloc) == ("https", "www.genomiagent.com")
        return tree[parsed.path.lstrip("/")]

    manifest = json.loads(fetch("https://www.genomiagent.com/.well-known/poppy.json"))
    assert manifest == {
        "protocol_version": "1.0", "organization": {"name": "Genomi", "domain": "www.genomiagent.com"},
        "web": {}, "tasks": {"endpoint": "https://www.genomiagent.com/poppy/tasks.json"},
    }
    index = json.loads(fetch(manifest["tasks"]["endpoint"]))["skill_index"]
    assert index["$schema"] == "https://schemas.agentskills.io/discovery/0.2.0/schema.json"
    (entry,) = index["skills"]
    skill = fetch(entry["url"])
    assert entry["digest"] == "sha256:" + hashlib.sha256(skill).hexdigest()
    assert entry["type"] == "skill-md"
    assert entry["name"] == "genomi-muse"
    assert skill.decode().startswith(f"---\nname: {entry['name']}\ndescription: {entry['description']}\n---\n")


def test_muse_install_and_reconnect_with_private_stdio(tmp_path, monkeypatch):
    tmp_path = tmp_path.resolve()
    monkeypatch.chdir(tmp_path)
    home = tmp_path / "Muse Genomi"
    skill = tmp_path / "workspace/custom-skills/genomi"
    env = {
        **os.environ, "HOME": str(tmp_path), "GENOMI_HOME": str(home),
        "GENOMI_MCP_BACKGROUND": "1", "GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS": "0.01",
        "GENOMI_SESSION_ID": "shared-parent", "PYTHONPATH": os.pathsep.join(sys.path),
    }
    cmd = [sys.executable, str(ROOT / "scripts/install_for_agents.py"), "--muse",
           "--skip-package", "--libraries", "setup-only", "--response-profile", "patient"]
    subprocess.run(cmd, env=env, check=True, timeout=90)
    assert (skill / "SKILL.md").read_bytes() == (ROOT / "integrations/muse/SKILL.md").read_bytes()
    assert (skill / "GUIDE.md").resolve() == ROOT / "SKILL.md"
    assert (skill / "genomi").resolve() == home / "bin/genomi"
    for entry in ("muse_transfer.py", "muse_check.py"):
        subprocess.run([sys.executable, entry, "--help"], cwd=skill, env=env, check=True, timeout=10)
    sample = vcf("demo.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60")
    # Import the module from the same directory that Muse uses. The installer
    # and two fresh stdio processes share settings, never an inherited grant.
    script = """
import sys
from muse_session import session
with session() as g:
    context = g.call('genomi.describe_context')
    assert context['active_response_profile']['id'] == 'patient'
    parsed = g.call('genomi.parse_source', source=sys.argv[1], user_nickname='owner')
    snapshot = parsed['active_genome_index']['agi_snapshot_id']
    result = g.call('genomi.invoke', tool='active_genome_index.classify_region_callability', params={'region':'1:23-23'})
    assert result['agi_snapshot_id'] == snapshot
with session() as new:
    info = new.call('genomi.describe_context')
    assert info['active_genome_index_access']['approved'] is False
    result = new.call('genomi.invoke', tool='active_genome_index.prepare_transfer', params={})
    assert result['recipient'].startswith('age1')
"""
    subprocess.run([sys.executable, "-c", script, sample["path"]], env=env, cwd=skill, check=True, timeout=120)
