"""Offline restore, owner binding and resumable publication on synthetic inputs."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest

from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime.context import agi_portable, storage
from genomi.runtime.context.agi_access import active_accessible_agi_record
from genomi.runtime.context.normalize import GENOMI_CONTEXT_ENV, GENOMI_SESSION_ENV
from tests.test_multi_intake import delivery, group, vcf


@pytest.fixture
def switch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(GENOMI_CONTEXT_ENV, raising=False)
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")

    def select(name):
        monkeypatch.setenv("GENOMI_HOME", str(tmp_path / name))
        monkeypatch.setenv(GENOMI_SESSION_ENV, f"test-restore-{name}")

    select("origin")
    return select


def _parse(source, *, owner="case", mode="compact"):
    result = call_operation(
        "genomi.parse_source",
        {
            "source": source,
            "user_nickname": owner,
            "storage_mode": mode,
        },
    )
    assert result["status"] == "completed"
    return result


def _export(path):
    run = active_accessible_agi_record()
    result = call_operation(
        "active_genome_index.export_backup",
        {
            "agi_snapshot_id": run["agi_snapshot_id"],
            "destination": str(path),
            "confirmed_by_user": True,
        },
    )
    assert result["sha256"] == sha256(path.read_bytes()).hexdigest()
    verified = call_operation(
        "active_genome_index.verify_backup",
        {
            "backup": str(path),
            "sha256": result["sha256"],
        },
    )
    assert result["defaults_applied"] == [
        {"parameter": "include_personal_evidence", "value": False}
    ]
    assert verified == {k: v for k, v in result.items() if k != "defaults_applied"}
    return {"backup": str(path), "sha256": result["sha256"]}


def _restore(backup, *, owner="case"):
    return call_operation(
        "active_genome_index.restore_backup",
        {
            **backup,
            "user_nickname": owner,
            "confirmed_by_user": True,
        },
    )


def _offline_backup(switch, tmp_path, *, mode="compact"):
    calls, copy_number, events = delivery()
    _parse(group(calls, copy_number), mode=mode)
    backup = _export(tmp_path / "selected.agi")
    for item in (calls, copy_number):
        Path(item["path"]).unlink()
    switch("destination")
    return backup, events


@pytest.mark.parametrize("mode", ["compact", "complete"])
def test_restore_then_extend_without_any_previous_sources(switch, tmp_path, mode):
    backup, events = _offline_backup(switch, tmp_path, mode=mode)
    restored = _restore(backup)
    assert restored["includes_archive"] is (mode == "complete")
    assert _restore(backup) == restored
    source = {**group(events), "base_agi_snapshot_id": restored["agi_snapshot_id"]}
    _parse(source, mode=mode)
    summary = call_operation("active_genome_index.summarize", {})
    assert len(summary["combined_evidence"]["members"]) == 3
    child = active_accessible_agi_record()
    assert child["agi_parent_snapshot_id"] == restored["agi_snapshot_id"]
    Path(events["path"]).unlink()
    next_backup = _export(tmp_path / "extended.agi")
    switch("third")
    reloaded = _restore(next_backup)
    assert reloaded["member_count"] == 3
    assert reloaded["includes_archive"] is (mode == "complete")
    region = call_operation(
        "active_genome_index.classify_region_callability", {"region": "1:41-80"}
    )
    events = region["combined_evidence"]["structural_observations"]
    assert sorted(row["event_type"] for row in events) == ["CNV", "DEL"]


@pytest.mark.parametrize(
    "malformed", [None, b"{bad", b"[]", b'{"agis":[],"agi_revisions":{},"users":{}}']
)
def test_corrupt_owner_registry_cannot_be_replaced_by_restore(
    switch, tmp_path, malformed
):
    calls, copy_number, _ = delivery()
    _parse(group(calls, copy_number))
    backup = _export(tmp_path / "selected.agi")
    switch("destination")
    _parse(calls["path"], owner="owner")
    before = active_accessible_agi_record()["agi_id"]
    with pytest.raises(OperationError) as rejected:
        _restore(backup, owner="different")
    assert rejected.value.details["reason"] == "member_owner_mismatch"
    assert active_accessible_agi_record()["agi_id"] == before
    registry = storage.registry_path()
    context = storage.context_path()
    selected = context.read_bytes()
    if malformed is None:
        registry.unlink()
    else:
        registry.write_bytes(malformed)
    with pytest.raises(OperationError):
        _restore(backup, owner="different")
    if malformed is None:
        assert not registry.exists()
    else:
        assert registry.read_bytes() == malformed
    assert context.read_bytes() == selected


def test_pretransaction_failure_can_retry_same_verified_backup(
    switch, tmp_path, monkeypatch
):
    backup, _ = _offline_backup(switch, tmp_path, mode="complete")

    def interrupt(*args, **kwargs):
        raise OSError("simulated failure before transaction creation")

    with monkeypatch.context() as patch:
        patch.setattr(agi_portable, "save_context_and_registry", interrupt)
        with pytest.raises(OperationError):
            _restore(backup)
    assert storage.load_registry()["agis"] == {}
    assert active_accessible_agi_record() is None
    restored = _restore(backup)
    assert restored["status"] == "completed"
    assert list(storage.load_registry()["agis"]) == [restored["agi_id"]]
    assert (
        active_accessible_agi_record()["agi_snapshot_id"] == restored["agi_snapshot_id"]
    )


def test_exact_verified_backup_can_repair_missing_registered_artifact(switch, tmp_path):
    backup, _ = _offline_backup(switch, tmp_path)
    restored = _restore(backup)
    path = Path(active_accessible_agi_record()["agi_path"])
    path.unlink()
    with pytest.raises(OperationError):
        _restore(backup, owner="wrong-owner")
    assert not path.exists()
    assert _restore(backup) == restored
    assert sha256(path.read_bytes()).hexdigest() == restored["agi_artifact_sha256"]
    summary = call_operation("active_genome_index.summarize", {})
    assert len(summary["combined_evidence"]["members"]) == 2


def test_recovery_never_replaces_occupied_registered_path(switch, tmp_path):
    backup, _ = _offline_backup(switch, tmp_path)
    _restore(backup)
    path = Path(active_accessible_agi_record()["agi_path"])
    path.unlink()
    path.write_bytes(b"foreign file at the registered location")
    with pytest.raises(OperationError):
        _restore(backup)
    assert path.read_bytes() == b"foreign file at the registered location"


def test_portable_sample_labels_still_match_new_inputs_while_blocking_other_samples(
    switch, tmp_path
):
    first = vcf(
        "first.vcf", "1 10 . A G . PASS . GT:DP:GQ 0/1:30:40", sample="alpha/beta"
    )
    _parse(first["path"])
    backup = _export(tmp_path / "labels.agi")
    Path(first["path"]).unlink()
    switch("destination")
    restored = _restore(backup)

    def append(label):
        second = vcf(
            "second.vcf", "1 20 . A T . PASS . GT:DP:GQ 0/1:30:40", sample=label
        )
        _parse({**group(second), "base_agi_snapshot_id": restored["agi_snapshot_id"]})

    with pytest.raises(OperationError) as mismatch:
        append("alpha/different")
    assert mismatch.value.details["reason"] == "sample_id_mismatch"
    append("alpha/beta")
    summary = call_operation("active_genome_index.summarize", {})
    assert len(summary["combined_evidence"]["members"]) == 2


@pytest.mark.parametrize("base_index,event_type", [(1, "CNV"), (2, "DEL")])
def test_structural_first_offline_extension_retains_events_and_masks(
    switch, tmp_path, base_index, event_type
):
    inputs = delivery()
    initial = inputs[base_index]
    _parse(initial["path"])
    backup = _export(tmp_path / "structural.agi")
    Path(initial["path"]).unlink()
    switch("destination")
    restored = _restore(backup)
    _parse({**group(inputs[0]), "base_agi_snapshot_id": restored["agi_snapshot_id"]})
    region = call_operation(
        "active_genome_index.classify_region_callability", {"region": "1:41-80"}
    )
    events = region["combined_evidence"].get("structural_observations", [])
    assert [row["event_type"] for row in events] == [event_type]
    assert events[0]["masks_reference"] == 1
    if event_type == "CNV":
        assert events[0]["metrics"]["CN"] == "1"
    else:
        assert events[0]["event_info"]["CIPOS"] == "-1,1"
    extended = _export(tmp_path / "extended.agi")
    assert (
        extended["sha256"] == sha256(Path(extended["backup"]).read_bytes()).hexdigest()
    )
