"""Storage and publication lifecycle on small synthetic delivery groups."""

from pathlib import Path
from unittest.mock import patch

import pytest

from genomi.active_genome_index.revisions import verify_immutable_agi_revision
from genomi.active_genome_index.source_intake import parse_source
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context
from tests.test_multi_intake import delivery, group


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "publication-test")
    monkeypatch.setenv("GENOMI_CONTEXT", "")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.chdir(tmp_path)
    return delivery()


def publish(files, *, force=False, confirmed=True):
    return call_operation("genomi.parse_source", {
        "source": group(*files, confirmed=confirmed), "user_nickname": "case", "force": force,
    })


def verified_path(run):
    path = Path(run["agi_path"])
    verify_immutable_agi_revision(
        path, expected_artifact_sha256=run["agi_artifact_sha256"], expected_snapshot_id=run["agi_snapshot_id"],
    )
    assert path.stat().st_nlink == 1
    assert path.stat().st_mode & 0o222 == 0
    assert path == Path(run["outputs"]["agi_path"])
    assert not Path(run["agi_build_path"]).exists()
    return path


def test_single_artifact_repeat_import_and_force_preserve_history(files):
    first = publish(files)
    run = context.active_agi_record()
    path = verified_path(run)
    assert Path(first["outputs"]["agi_path"]) == path
    assert [p for p in Path(run["work_dir"]).rglob("*.sqlite") if p.is_file()] == [path]
    with pytest.raises(OperationError) as blocked:
        publish(files, confirmed=False)
    assert blocked.value.details["reason"] == "sample_identity_confirmation_required"
    repeated = publish(reversed(files))
    assert repeated["steps"][0]["result"]["status"] == "cached"
    assert verified_path(context.active_agi_record()) == path
    publish(files, force=True)
    latest = verified_path(context.active_agi_record())
    assert latest != verified_path(run)
    for member in files:
        Path(member["path"]).unlink()
    result = call_operation("active_genome_index.classify_region_callability", {"region": "1:41-80"})
    assert len(result["combined_evidence"]["structural_observations"]) == 2


def test_registered_integrity_failure_needs_deliberate_rebuild(files):
    publish(files)
    damaged = verified_path(context.active_agi_record())
    damaged.chmod(0o600)
    damaged.write_bytes(b"damaged")
    with pytest.raises(OperationError):
        publish(files)
    publish(files, force=True)
    assert verified_path(context.active_agi_record()) != damaged
    assert damaged.read_bytes() == b"damaged"


@pytest.mark.parametrize("standalone", [False, True])
def test_retry_after_registry_failure_reuses_verified_composite(files, standalone):
    if standalone:
        work = Path(parse_source(group(*files))["outputs"]["agi_path"])
    with patch("genomi.runtime.context.agi_selection.save_context_and_registry", side_effect=OSError):
        with pytest.raises(OperationError):
            publish(files)
    if standalone:
        assert work.is_file()
    assert context.active_agi_record() is None
    retry = publish(files)
    assert retry["steps"][0]["result"]["status"] == "cached"
    run = context.active_agi_record()
    assert [p for p in Path(run["work_dir"]).rglob("*.sqlite") if p.is_file()] == [verified_path(run)]


def test_failed_force_registration_keeps_previous_pin_and_resumes_new_group(files):
    publish(files)
    original = verified_path(context.active_agi_record())
    with patch("genomi.runtime.context.agi_selection.save_context_and_registry", side_effect=OSError):
        with pytest.raises(OperationError):
            publish(files, force=True)
    assert verified_path(context.active_agi_record()) == original
    retry = publish(files)
    assert retry["steps"][0]["result"]["status"] == "cached"
    latest = verified_path(context.active_agi_record())
    assert latest != original
    assert set(latest.parent.glob("*.sqlite")) == {original, latest}


@pytest.mark.parametrize("managed", [True, False])
def test_incomplete_layout_is_rebuilt_before_reuse(files, managed):
    if managed:
        publish(files)
        old = context.active_agi_record()["agi_snapshot_id"]
    else:
        old = parse_source(group(*files))["steps"][0]["result"]["agi_snapshot_id"]
    with patch(
        "genomi.active_genome_index.source_intake.multi.active_genome_index_readiness",
        return_value={"complete": False, "reason": "depth_rebuild_required"},
    ):
        result = publish(files) if managed else parse_source(group(*files))
    step = result["steps"][0]["result"]
    assert step["status"] == "completed"
    assert step["agi_snapshot_id"] != old
    if managed:
        verified_path(context.active_agi_record())
