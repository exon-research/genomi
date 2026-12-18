import hashlib
from pathlib import Path

import pytest

from genomi.active_genome_index.portable import transfer
from tests.test_agi_transfer import device as device, _assert_evidence, _export, _invoke, _parse, _restore


def test_overwrite_transfer_requires_both_confirmations_and_an_existing_file(device):
    original = _parse()
    desktop = _invoke("prepare_transfer")["recipient"]
    device("muse")
    muse = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    path = Path("outbound.agi.age")
    _export(original, muse, path, overwrite_file_confirmed_by_user=True, rejected=True)
    assert not path.exists()
    first = _export(original, desktop, path)
    for flags in ({}, {"overwrite_file_confirmed_by_user": False},
                  {"overwrite_file_confirmed_by_user": True, "confirmed_by_user": False}):
        _export(original, muse, path, **flags, rejected=True)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == first["sha256"]

    sent = _export(original, muse, path, overwrite_file_confirmed_by_user=True)
    assert sent["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert sent["size_bytes"] == path.stat().st_size
    assert path.stat().st_mode & 0o777 == 0o600
    device("muse")
    restored = _restore(path, sent["sha256"], "Muse owner")
    assert restored["agi_snapshot_id"] == sent["agi_snapshot_id"]
    assert sent["agi_origin_snapshot_id"] == original["agi_snapshot_id"]


def test_transfer_overwrite_rejects_symlink_and_directory(device):
    original = _parse()
    recipient = _invoke("prepare_transfer")["recipient"]
    target = Path("target.agi.age")
    saved = _export(original, recipient, target)
    path = Path("link.agi.age")
    path.symlink_to(target)
    _export(original, recipient, path, overwrite_file_confirmed_by_user=True, rejected=True)
    assert path.is_symlink()
    assert hashlib.sha256(target.read_bytes()).hexdigest() == saved["sha256"]
    directory = Path("directory.agi.age")
    directory.mkdir()
    _export(original, recipient, directory, overwrite_file_confirmed_by_user=True, rejected=True)
    assert directory.is_dir()


@pytest.mark.parametrize("event", ["failure", "replace", "modify", "remove"])
def test_transfer_overwrite_preserves_destination_on_interruption(device, monkeypatch, event):
    original = _parse()
    recipient = _invoke("prepare_transfer")["recipient"]
    directory = Path("transfers")
    directory.mkdir()
    path = directory / "saved.agi.age"
    _export(original, recipient, path)
    previous = path.read_bytes()
    encrypt = transfer.encrypt_io
    attempted = False

    def interrupted(plain, encrypted, keys):
        nonlocal attempted
        attempted = True
        assert path.read_bytes() == previous
        if event == "failure":
            encrypted.write(b"partial")
            raise transfer.EncryptError("test failure")
        encrypt(plain, encrypted, keys)
        if event == "replace":
            other = directory / "concurrent.agi.age"
            other.write_bytes(b"concurrent")
            other.replace(path)
        elif event == "modify":
            path.write_bytes(b"concurrent")
        else:
            path.unlink()

    monkeypatch.setattr(transfer, "encrypt_io", interrupted)
    _export(original, recipient, path, overwrite_file_confirmed_by_user=True, rejected=True)
    assert attempted
    if event == "remove":
        assert list(directory.iterdir()) == []
    else:
        assert list(directory.iterdir()) == [path]
        assert path.read_bytes() == (previous if event == "failure" else b"concurrent")


def _replacement(original):
    return {"replace_agi_snapshot_id": original["agi_snapshot_id"], "overwrite_index_confirmed_by_user": True}


def test_replace_selected_index_preserves_ownership_and_archived_evidence(device):
    original = _parse(complete=True)
    recipient = _invoke("prepare_transfer")["recipient"]
    path = Path("incoming.agi.age")
    sent = _export(original, recipient, path)
    owner = "Desktop owner"
    target = _replacement(original)
    for invalid in ({"replace_agi_snapshot_id": original["agi_snapshot_id"]},
                    {"overwrite_index_confirmed_by_user": True},
                    {**target, "confirmed_by_user": False},
                    {**target, "replace_agi_snapshot_id": sent["agi_snapshot_id"]}):
        _restore(path, sent["sha256"], owner, rejected=True, **invalid)
    _restore(path, "0" * 64, owner, rejected=True, **target)
    _restore(path, sent["sha256"], "Other", rejected=True, **target)
    device("desktop", "other")
    _restore(path, sent["sha256"], owner, rejected=True, **target)
    device("desktop")
    assert _invoke("list")["users"][0]["agi_ids"] == [original["agi_id"]]
    restored = _restore(path, sent["sha256"], owner, **target)
    assert restored["previous_agi_id"] == original["agi_id"]
    assert restored["previous_agi_snapshot_id"] == original["agi_snapshot_id"]
    _assert_evidence(sent, restored)
    _restore(path, sent["sha256"], owner, rejected=True, **target)
    _restore(path, sent["sha256"], owner, rejected=True, **_replacement(restored))
    device("desktop", "recovery")
    inventory = _invoke("list")
    user, = inventory["users"]
    assert user["agi_ids"] == [restored["agi_id"]]
    assert user["active_agi_id"] == restored["agi_id"]
    assert user["agi_previous_ids"] == [original["agi_id"]]
    old = next(index for index in inventory["active_genome_indexes"] if index["agi_id"] == original["agi_id"])
    assert old["users"][0]["previous"] is True
    assert old["users"][0]["user_id"] == user["user_id"]
    _invoke("assign_user_genome", nickname=owner, agi_id=original["agi_id"], set_active=True)
    _invoke("verify_integrity", agi_snapshot_id=original["agi_snapshot_id"], rejected=True)
    _invoke("approve_access", agi_id=original["agi_id"], approved_by_user=True)
    assert _invoke("verify_integrity", agi_snapshot_id=original["agi_snapshot_id"])["original_bytes"] == "verified"
    assert _invoke("list")["users"][0]["active_agi_id"] == original["agi_id"]


@pytest.mark.parametrize("change", ["revoke", "reapprove", "select"])
def test_restore_stops_if_destination_changes_during_decryption(device, monkeypatch, change):
    original = _parse()
    recipient = _invoke("prepare_transfer")["recipient"]
    path = Path("incoming.agi.age")
    sent = _export(original, recipient, path)
    decrypt = transfer.decrypt_io
    observed = []

    def interrupt(*args):
        decrypt(*args)
        if change == "select":
            device("desktop", "second")
            _parse(complete=True)
            device("desktop")
        else:
            _invoke("revoke_access", agi_id=original["agi_id"])
            if change == "reapprove":
                _invoke("approve_access", agi_id=original["agi_id"], approved_by_user=True)
        observed.append(_invoke("list")["users"])

    monkeypatch.setattr(transfer, "decrypt_io", interrupt)
    _restore(path, sent["sha256"], "Desktop owner", rejected=True, **_replacement(original))
    assert observed == [_invoke("list")["users"]]


def test_restoring_to_old_nickname_cannot_displace_renamed_owner(device):
    original = _parse()
    path = Path("incoming.agi.age")
    sent = _export(original, _invoke("prepare_transfer")["recipient"], path)
    _invoke("rename_user", nickname="Desktop owner", new_nickname="Renamed")
    _restore(path, sent["sha256"], "Desktop owner", rejected=True)
    user, = _invoke("list")["users"]
    assert user["nickname"] == "Renamed"
    assert user["agi_ids"] == [original["agi_id"]]
