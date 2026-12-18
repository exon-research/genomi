"""Exercise both ends of an encrypted index transfer through MCP on synthetic genomes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pyrage
import pytest

from genomi.interfaces.mcp import handle_request
from genomi.operations import call_operation
from genomi.runtime import context
from tests.test_multi_intake import delivery, group, vcf


@pytest.fixture
def device(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    monkeypatch.delenv("GENOMI_SHARED_EVIDENCE_DB", raising=False)

    def select(name, session="initial"):
        monkeypatch.setenv("GENOMI_HOME", str(tmp_path.resolve() / name))
        monkeypatch.setenv("GENOMI_SESSION_ID", f"{name}-{session}")

    select("desktop")
    return select


def _invoke(name, *, rejected=False, **params):
    operation = f"active_genome_index.{name}"
    response = handle_request({
        "jsonrpc": "2.0", "method": "tools/call", "id": 1,
        "params": {"name": "genomi.invoke", "arguments": {"tool": operation, "params": params}},
    })["result"]
    payload = json.loads(response["content"][0]["text"])
    assert response.get("isError", False) is rejected, payload
    assert payload["dispatched_tool"] == operation
    return payload


def _parse(*, complete=False):
    files = delivery() if complete else [vcf("array.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60")]
    parsed = call_operation("genomi.parse_source", {
        "source": group(*files) if complete else files[0]["path"],
        "user_nickname": "Desktop owner",
        "storage_mode": "complete" if complete else "compact",
    })
    assert parsed["status"] == "completed"
    for item in files:
        Path(item["path"]).unlink()
    return context.active_accessible_agi_record()


def _export(run, recipient, path, **overrides):
    params = {"destination": str(path), "recipient": recipient, "confirmed_by_user": True,
              "agi_snapshot_id": run["agi_snapshot_id"]}
    return _invoke("export_transfer", **{**params, **overrides})


def _restore(path, sha256, nickname, **overrides):
    params = {"backup": str(path), "sha256": sha256, "user_nickname": nickname, "confirmed_by_user": True}
    return _invoke("restore_transfer", **{**params, **overrides})


def _assert_evidence(saved, restored):
    assert restored["sha256"] == saved["sha256"]
    assert restored["agi_snapshot_id"] == saved["agi_snapshot_id"]
    assert restored["includes_archive"] is False
    run = context.active_accessible_agi_record()
    assert run["agi_id"] == restored["agi_id"]
    assert run.get("agi_archive_sha256") is None
    observed = _invoke("classify_region_callability", region="1:41-80")
    assert observed["agi_snapshot_id"] == restored["agi_snapshot_id"]
    events = observed["combined_evidence"]["structural_observations"]
    assert [row["event_type"] for row in events] == ["CNV", "DEL"]
    assert observed["covered_bases"] == 20
    return run


def test_desktop_to_muse_and_back_with_archived_originals_and_distinct_sessions(device):
    original = _parse(complete=True)
    assert original["agi_archive_sha256"]
    desktop = _invoke("prepare_transfer")["recipient"]
    device("muse")
    muse = _invoke("prepare_transfer")["recipient"]
    assert muse != desktop
    assert context.active_accessible_agi_record() is None

    device("desktop")
    package = Path("outbound.agi.age")
    sent = _export(original, muse, package)
    assert sent["includes_archive"] is False
    assert sent["sha256"] == hashlib.sha256(package.read_bytes()).hexdigest()
    assert sent["size_bytes"] == package.stat().st_size
    assert package.stat().st_mode & 0o777 == 0o600

    device("muse", "receive")
    assert _invoke("prepare_transfer")["recipient"] == muse
    received = _restore(package, sent["sha256"], "Muse owner")
    assert _restore(package, sent["sha256"], "Muse owner")["agi_id"] == received["agi_id"]
    package.unlink()
    remote = _assert_evidence(sent, received)
    back = Path("return.agi.age")
    returned = _export(remote, desktop, back)
    device("muse", "new-chat")
    assert context.active_accessible_agi_record() is None

    device("desktop", "receive")
    _restore(back, returned["sha256"], "Someone else", rejected=True)
    assert context.active_accessible_agi_record() is None
    restored = _restore(back, returned["sha256"], "Desktop owner")
    _assert_evidence(returned, restored)
    registry = context.load_registry()
    assert len(registry["users"]) == 1
    assert set(registry["agis"]) == {original["agi_id"], restored["agi_id"]}
    assert registry["agis"][original["agi_id"]]["agi_archive_sha256"] == original["agi_archive_sha256"]
    device("desktop", "new-chat")
    assert context.active_accessible_agi_record() is None


def test_export_requires_approval_confirmation_new_destination_and_valid_recipient(device):
    original = _parse()
    key = pyrage.x25519.Identity.generate()
    recipient = str(key.to_public())
    path = Path("sample.agi.age")
    _export(original, recipient, path, confirmed_by_user=False, rejected=True)
    _export(original, recipient, path, agi_snapshot_id="another", rejected=True)
    _export(original, "invalid", path, rejected=True)
    _export(original, recipient, Path("sample.agi"), rejected=True)
    device("desktop", "unapproved")
    _export(original, recipient, path, rejected=True)
    device("desktop")
    saved = _export(original, recipient, path)
    _export(original, recipient, path, rejected=True)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == saved["sha256"]
    # An independent age recipient can decrypt to a verified portable AGI.
    plaintext = Path("local.agi")
    plaintext.write_bytes(pyrage.decrypt(path.read_bytes(), [key]))
    verified = _invoke("verify_backup", backup=str(plaintext))
    assert verified["agi_snapshot_id"] == saved["agi_snapshot_id"]
    assert verified["includes_archive"] is False


def test_restore_requires_confirmation_recipient_digest_and_authenticated_ciphertext(device):
    device("muse")
    recipient = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    original = _parse()
    path = Path("copy.agi.age")
    digest = _export(original, recipient, path)["sha256"]
    device("third-device")
    _invoke("prepare_transfer")
    _restore(path, digest, "Local", rejected=True)
    assert context.load_registry()["agis"] == {}

    device("muse")
    _restore(path, digest, "Local", confirmed_by_user=False, rejected=True)
    _restore(path, "0" * 64, "Local", rejected=True)
    ciphertext = path.read_bytes()
    damaged = bytearray(ciphertext)
    damaged[len(damaged) // 2] ^= 1
    for invalid in (damaged, ciphertext[:-1], ciphertext + b"extra"):
        path.write_bytes(invalid)
        _restore(path, hashlib.sha256(invalid).hexdigest(), "Local", rejected=True)
    assert context.load_registry()["agis"] == {}
    assert context.active_accessible_agi_record() is None


def test_transfer_cannot_import_a_full_archive_encrypted_by_another_client(device):
    device("muse")
    public = pyrage.x25519.Recipient.from_str(_invoke("prepare_transfer")["recipient"])
    device("desktop")
    original = _parse(complete=True)
    local = Path("full.agi")
    backup = _invoke("export_backup", agi_snapshot_id=original["agi_snapshot_id"],
                     destination=str(local), confirmed_by_user=True)
    assert backup["includes_archive"] is True
    payload = pyrage.encrypt(local.read_bytes(), [public])
    package = Path("full.agi.age")
    package.write_bytes(payload)
    device("muse")
    _restore(package, hashlib.sha256(payload).hexdigest(), "Local", rejected=True)
    assert context.load_registry()["agis"] == {}


def test_revocation_during_encryption_prevents_publication(device, monkeypatch):
    from genomi.active_genome_index.portable import transfer

    original = _parse()
    recipient = _invoke("prepare_transfer")["recipient"]
    path = Path("revoked.agi.age")
    encrypt = transfer.encrypt_io

    def revoke_after_encryption(*args):
        encrypt(*args)
        call_operation("active_genome_index.revoke_access", {"agi_id": original["agi_id"]})

    monkeypatch.setattr(transfer, "encrypt_io", revoke_after_encryption)
    _export(original, recipient, path, rejected=True)
    assert context.active_accessible_agi_record() is None
    assert not path.exists()
