"""Offline portability, proof of ownership and exact local recovery on synthetic fixtures."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

import pytest

from genomi.active_genome_index import archive
from genomi.active_genome_index.identity import source_content_sha256
from genomi.active_genome_index.portable.container import read_backup, write_backup
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.operations.registry.handlers_portable import (
    _agi_export_backup,
    _agi_restore_backup,
    _agi_verify_backup,
)
from genomi.runtime import context
from genomi.runtime.context.agi_registry import save_agi_to_registry
from tests.test_multi_intake import delivery, group, vcf


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "first-device"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "first-session")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    monkeypatch.delenv("GENOMI_SHARED_EVIDENCE_DB", raising=False)


def _parse(source, **options):
    result = call_operation("genomi.parse_source", dict(source=source, user_nickname="Original owner", **options))
    assert result["status"] == "completed"
    return context.active_accessible_agi_record()


def _export(run, target="backup.agi"):
    return _agi_export_backup(dict(agi_snapshot_id=run["agi_snapshot_id"], destination=str(target),
                                   confirmed_by_user=True))


def _restore(result, path="backup.agi", nickname="New owner"):
    return _agi_restore_backup(dict(backup=str(path), sha256=result["sha256"], user_nickname=nickname,
                                    confirmed_by_user=True))


def _pin_archive(run, paths):
    files = [(p, source_content_sha256(p)) for p in paths]
    manifest = archive.capture(files)
    save_agi_to_registry({**run, "agi_archive_sha256": manifest})
    return manifest


def test_complete_backup_recovers_on_a_new_device_without_originals(tmp_path, monkeypatch):
    backup = tmp_path / "transfer.agi"
    with tempfile.TemporaryDirectory(dir=tmp_path) as old_device:
        monkeypatch.chdir(old_device)
        monkeypatch.setenv("GENOMI_HOME", str(Path(old_device) / "home"))
        files = delivery()
        paths = [Path(item["path"]) for item in files]
        run = _parse(group(*files))
        expected = {source_content_sha256(p): p.read_bytes() for p in paths}
        manifest = _pin_archive(run, paths)
        for path in paths:
            path.unlink()
        saved = _export(run, backup)
        assert saved["includes_archive"] and saved["member_count"] == 3
        assert saved["agi_origin_snapshot_id"] == run["agi_snapshot_id"]
        assert saved["agi_snapshot_id"] != run["agi_snapshot_id"]
        assert saved["sha256"] == hashlib.sha256(backup.read_bytes()).hexdigest()
        assert saved["size_bytes"] == backup.stat().st_size
        assert backup.stat().st_mode & 0o777 == 0o600
        monkeypatch.chdir(tmp_path)

    # A separate process sees only this package and an empty home. There is
    # no original registry, evidence DB, canonical VCF, manifest, or cache.
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "second-device"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "second-session")
    script = """
import json, sys
from genomi.operations import call_operation
from genomi.runtime import context
path, digest = sys.argv[1:]
verified = call_operation('active_genome_index.verify_backup', dict(backup=path))
assert verified['sha256'] == digest
assert not context.load_registry()['agis']
restored = call_operation('active_genome_index.restore_backup', dict(
    backup=path, sha256=digest, user_nickname='Local owner', confirmed_by_user=True))
observed = call_operation('active_genome_index.classify_region_callability', {'region':'1:41-80'})
assert observed['agi_snapshot_id'] == restored['agi_snapshot_id']
events = observed['combined_evidence']['structural_observations']
assert [r['event_type'] for r in events] == ['CNV','DEL']
print(json.dumps(restored))
"""
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    result = subprocess.run([sys.executable, "-c", script, str(backup), saved["sha256"]],
                            check=True, capture_output=True, text=True, env=env, timeout=60)
    fresh = json.loads(result.stdout)
    run = context.active_accessible_agi_record()
    assert fresh["agi_id"] == run["agi_id"]
    assert all(fresh[key] == value for key, value in saved.items())
    assert run["agi_member_digests"] == sorted(expected)
    assert run["agi_archive_sha256"] == manifest
    assert run["agi_origin_snapshot_id"] == saved["agi_origin_snapshot_id"]
    assert Path(run["agi_path"]).stat().st_mode & 0o777 == 0o400
    assert not run.get("agi_intake_source_path")
    recovered = archive.restore(manifest, tmp_path / "recovered")
    assert {key: path.read_bytes() for key, path in recovered.items()} == expected
    backup.unlink()
    assert len(call_operation("active_genome_index.summarize", {})["combined_evidence"]["members"]) == 3
    monkeypatch.setenv("GENOMI_SESSION_ID", "no-grant")
    assert context.active_accessible_agi_record() is None


def test_no_local_labels_or_paths_and_repeat_restore_is_owner_bound(tmp_path, monkeypatch):
    sample = str(tmp_path / "personal-path.bam")
    source = Path(vcf("private-name.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60", sample=sample)["path"])
    source.write_text(source.read_text().replace("#CHROM", f"##pipelineCommand=run {source}\n#CHROM"))
    run = _parse(str(source))
    source.unlink()
    saved = _export(run)
    payload = Path("backup.agi").read_bytes()
    assert not saved["includes_archive"]
    assert all(label.encode() not in payload for label in (str(tmp_path), source.name, "Original owner", "first-session"))
    with pytest.raises(OperationError) as refused:
        _restore(saved, nickname="Wrong owner")
    assert refused.value.details["reason"] == "member_owner_mismatch"

    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "replacement"))
    first = _restore(saved)
    assert _restore(saved) == first
    with pytest.raises(OperationError) as blocked:
        _restore(saved, nickname="Wrong owner")
    assert blocked.value.details["reason"] == "member_owner_mismatch"
    assert len(context.load_registry()["agis"]) == len(context.load_registry()["users"]) == 1
    proof = call_operation("active_genome_index.classify_genotype_support",
                           {"chrom": "1", "pos": 23, "ref": "A", "alt": "G"})
    assert proof["sample_observation"]["alt_allele_count"] == 1
    assert proof["agi_snapshot_id"] == first["agi_snapshot_id"]
    again = _export(context.active_accessible_agi_record(), "second.agi")
    assert again["agi_origin_snapshot_id"] == first["agi_snapshot_id"]
    assert again["member_count"] == 1


def test_restore_through_an_alias_of_the_parent_directory(tmp_path, monkeypatch):
    saved = _export(_parse(delivery()[0]["path"]))
    parent = tmp_path / "parent"
    parent.mkdir()
    alias = tmp_path / "parent-alias"
    alias.symlink_to(parent, target_is_directory=True)
    monkeypatch.setenv("GENOMI_HOME", str(alias / "home"))
    first = _restore(saved)
    revision = Path(context.active_accessible_agi_record()["agi_path"])
    assert revision.is_relative_to(parent.resolve() / "home")
    assert _restore(saved) == first
    assert context.active_accessible_agi_record()["agi_snapshot_id"] == first["agi_snapshot_id"]


def test_confirmation_selection_integrity_and_destination_exclusivity():
    run = _parse(delivery()[0]["path"])
    target = Path("occupied.agi")
    target.write_bytes(b"already here")
    with pytest.raises(OperationError) as existing:
        _export(run, target)
    assert existing.value.details["reason"] == "destination_exists"
    assert target.read_bytes() == b"already here"
    with pytest.raises(OperationError) as confirmation:
        _agi_export_backup(dict(confirmed_by_user="true", destination="a.agi", agi_snapshot_id=run["agi_snapshot_id"]))
    assert confirmation.value.code == "confirmation_required"
    with pytest.raises(OperationError) as unfocused:
        _export({"agi_snapshot_id": "another"})
    assert unfocused.value.details["reason"] == "approved_active_snapshot_required"
    context.revoke_agi_access()
    with pytest.raises(OperationError) as denied:
        _export(run)
    assert denied.value.details["reason"] == "approved_active_snapshot_required"
    context.approve_agi_access(agi_id=run["agi_id"])
    artifact = Path(run["agi_path"])
    artifact.chmod(0o600)
    with artifact.open("ab") as out:
        out.write(b"unexpected")
    with pytest.raises(OperationError) as corrupt:
        _export(run)
    assert corrupt.value.details["reason"] == "agi_integrity_failed"
    assert not Path("backup.agi").exists()


def test_capped_snapshot_cannot_be_portable():
    src = vcf("capped.vcf", "1 1 . A G . PASS . GT 0/1", "1 2 . C G . PASS . GT 0/1")
    run = _parse(src["path"], max_records=1)
    with pytest.raises(OperationError) as failure:
        _export(run)
    assert failure.value.details["reason"] == "complete_snapshot_required"


def test_archive_must_cover_every_indexed_member():
    files = delivery()
    run = _parse(group(*files))
    _pin_archive(run, [Path(files[0]["path"])])
    with pytest.raises(OperationError) as partial:
        _export(run)
    assert partial.value.details["reason"] == "archive_member_mismatch"
    assert not Path("backup.agi").exists()


def test_damaged_backup_and_mismatched_pins_leave_no_registration(tmp_path, monkeypatch):
    saved = _export(_parse(delivery()[0]["path"]))
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "fresh"))
    with pytest.raises(OperationError) as failure:
        _restore({"sha256": "0" * 64})
    assert failure.value.details["reason"] == "backup_sha256_mismatch"
    with pytest.raises(OperationError) as confirmation:
        _agi_restore_backup(dict(backup="backup.agi", sha256=saved["sha256"], user_nickname="Local owner"))
    assert confirmation.value.code == "confirmation_required"
    payload = bytearray(Path("backup.agi").read_bytes())
    payload[len(payload) // 2] ^= 1
    for damaged in (payload, payload[:100], payload + b"x"):
        Path("damaged.agi").write_bytes(damaged)
        with pytest.raises(OperationError):
            _agi_verify_backup({"backup": "damaged.agi"})
        with pytest.raises(OperationError):
            _restore({"sha256": hashlib.sha256(damaged).hexdigest()}, "damaged.agi")
    assert not context.load_registry()["agis"]


@pytest.mark.parametrize("modification,reason", [
    ("create trigger t after insert on records begin delete from records; end", "unsupported_backup_schema"),
    ("""insert into metadata values('vcf_path','"/outside.vcf"')""", "unexpected_backup_metadata"),
    ("update stats set value='22' where key='total_records'", "record_count_mismatch"),
    ("update agi_members set role='array' where is_primary=1", "index_membership_mismatch"),
    ("delete from agi_member_identity", "missing_member_identity"),
    ("update agi_member_identity set fingerprint=x'0301'", "invalid_member_fingerprint"),
    ("insert into agi_original_filters values(991,'PASS')", "invalid_original_filters"),
])
def test_even_self_consistent_repackaging_requires_a_safe_index(modification, reason, tmp_path, monkeypatch):
    saved = _export(_parse(group(*delivery())))
    path = tmp_path / "staged.sqlite"
    read_backup(Path("backup.agi"), saved["sha256"], path, tmp_path / "objects")
    with closing(sqlite3.connect(path)) as db:
        db.execute(modification)
        db.commit()
    result = write_backup(Path("repacked.agi"), path, ())
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "replacement"))
    with pytest.raises(OperationError) as failure:
        _restore({"sha256": result.sha256}, "repacked.agi")
    assert failure.value.details["reason"] == reason
    assert not context.load_registry()["agis"]


def test_verified_upgrade_has_repeatable_current_pins_and_retains_the_archive(tmp_path, monkeypatch):
    from tests.support.active_genome_index.migration_fixtures import stage_portable_version

    files = delivery()
    run = _parse(group(*files))
    paths = [Path(item["path"]) for item in files]
    manifest = _pin_archive(run, paths)
    with monkeypatch.context() as writer:
        stage_portable_version(writer)
        saved = _export(run)
    for path in paths:
        path.unlink()
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "replacement"))
    checked = _agi_verify_backup({"backup": "backup.agi", "sha256": saved["sha256"]})
    assert checked["upgraded_from_schema_version"] == 12
    assert checked["agi_origin_snapshot_id"] == run["agi_snapshot_id"]
    for key in ("agi_snapshot_id", "agi_artifact_sha256"):
        assert checked[f"backup_{key}"] == saved[key] != checked[key]
    assert checked["sha256"] == saved["sha256"]
    assert not context.load_registry()["agis"]
    restored = _restore(saved)
    assert restored == _restore(saved)
    assert all(restored[key] == val for key, val in checked.items())
    assert context.active_accessible_agi_record()["agi_archive_sha256"] == manifest
    assert archive.audit(manifest, deep=True)["status"] == "verified"
    assert hashlib.sha256(Path("backup.agi").read_bytes()).hexdigest() == saved["sha256"]
    with pytest.raises(OperationError, match="backup") as caught:
        _restore(saved, nickname="Separate owner")
    assert caught.value.details["reason"] == "member_owner_mismatch"


@pytest.mark.parametrize("version,change,reason", [
    (12, "update records set format='GT:DP:DP'", "invalid_agi_sample_format"),
    (12, "update stats set value='5' where key='total_records'", "record_count_mismatch"),
    (12, "delete from metadata where key='agi_build_revision'", "complete_snapshot_required"),
    (12, "create index extra on records(pos)", "unsupported_backup_schema"),
    (12, "insert into metadata values('agi_origin_measurements_changed','true')", "unexpected_backup_metadata"),
    (11, None, "complete_snapshot_required"),
    (99, None, "complete_snapshot_required"),
])
def test_only_finished_verified_evidence_can_be_upgraded(tmp_path, monkeypatch, version, change, reason):
    from tests.support.active_genome_index.migration_fixtures import stage_portable_version

    source = vcf("case.vcf", "1 12 rs12 A C . PASS . GT:DP:GQ 0/1:25:44")
    with monkeypatch.context() as writer:
        stage_portable_version(writer, version=version, edit=change)
        saved = _export(_parse(source["path"]))
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "replacement"))
    for action in (lambda: _agi_verify_backup({"backup": "backup.agi"}), lambda: _restore(saved)):
        with pytest.raises(OperationError) as caught:
            action()
        assert caught.value.details["reason"] == reason
        assert not context.load_registry()["agis"]
        assert not context.load_registry()["users"]
        assert hashlib.sha256(Path("backup.agi").read_bytes()).hexdigest() == saved["sha256"]
