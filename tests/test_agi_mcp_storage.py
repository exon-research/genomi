"""Exercise the public worker handoff when an operation changes the selected revision."""

import json
from pathlib import Path

from genomi.interfaces.mcp import handle_request
from genomi.runtime import background_jobs
from tests.test_multi_intake import delivery, group


def _call(name, **arguments):
    response = handle_request({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }, transport="stdio")["result"]
    result = json.loads(response["content"][0]["text"])
    assert not response.get("isError"), result
    if result.get("status") != "in_progress":
        return result
    job = result["job_id"]
    assert background_jobs.wait_for_job(job, timeout_seconds=90)["status"] == "completed"
    return _call("genomi.check_background_job", job_id=job)["operation_result"]


def _agi(name, **params):
    return _call("genomi.invoke", tool="active_genome_index." + name, params=params)


def test_workers_receive_and_return_the_correct_snapshot_during_offline_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "1")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS", "0.01")
    monkeypatch.setenv("GENOMI_SESSION_ID", "storage-lifecycle")
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "old"))
    monkeypatch.chdir(tmp_path)
    calls, cnv, sv = delivery()
    prior = _call("genomi.parse_source", source=group(calls, cnv), user_nickname="demo", storage_mode="complete")
    first = prior["active_genome_index"]["agi_snapshot_id"]
    for item in (calls, cnv):
        Path(item["path"]).unlink()
    added = _call("genomi.parse_source", source={**group(sv), "base_agi_snapshot_id": first}, storage_mode="complete")
    current = added["active_genome_index"]["agi_snapshot_id"]
    assert current != first
    Path(sv["path"]).unlink()
    backup = str(tmp_path / "offline.agi")
    saved = _agi("export_backup", agi_snapshot_id=current, confirmed_by_user=True, destination=backup)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "new"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "restored")
    restored = _agi("restore_backup", backup=backup, sha256=saved["sha256"], user_nickname="new",
                    confirmed_by_user=True)
    assert restored["agi_origin_snapshot_id"] == current
    rebuilt = _agi("reanalyze", agi_snapshot_id=restored["agi_snapshot_id"], confirmed_by_user=True)
    assert rebuilt["agi_parent_snapshot_id"] == restored["agi_snapshot_id"]
    check = _agi("verify_integrity", agi_snapshot_id=rebuilt["agi_snapshot_id"])
    assert check["original_bytes"] == "verified"
    assert check["structural_observations"] == 3
