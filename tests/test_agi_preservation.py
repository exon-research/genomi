"""Public operations on disposable local evidence, including complete recovery."""

import hashlib
import json
from pathlib import Path

import pytest

from genomi.active_genome_index import archive
from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context
from genomi.runtime.background_jobs import operation_params_digest
from tests.test_agi_extension import append, selected
from tests.test_agi_originals import publish
from tests.test_multi_intake import delivery, group, vcf


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "preservation")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.chdir(tmp_path)


def operation(verb, **params):
    return call_operation("genomi.invoke", {
        "tool": f"active_genome_index.{verb}", "params": {"agi_snapshot_id": selected(), **params},
    })


def collect(**params):
    return call_operation("active_genome_index.collect_archive", {"confirmed_by_user": True, **params})


def verify():
    return operation("verify_integrity")


def extract(destination="rehydrated"):
    return operation("extract_originals", destination=str(Path(destination).resolve()), confirmed_by_user=True)


def files_in(folder):
    return {p.name: p.read_bytes() for p in Path(folder).rglob("*") if p.is_file()}


def originals(files):
    return {Path(m["path"]).name: Path(m["path"]).read_bytes() for m in files}


def test_compact_checks_each_original_and_never_promises_byte_recovery():
    files = delivery()
    response = publish(group(*files))
    report = present_result("genomi.parse_source", response)["preservation"]
    assert report["storage_mode"] == "compact"
    assert report["original_bytes"] == "not_retained"
    assert report["original_count"] == 3
    assert report["integrity"] == "not_checked"
    assert report["backup"] == {"export_scope": "analysis_only", "verification": "not_checked",
                                 "verify_with": "active_genome_index.verify_backup"}
    assert {row["scope"] for row in report["input_scope"]} == {
        "recorded_calls_and_intervals", "copy_number_events", "structural_events",
    }
    assert report["retained_evidence"] == {
        "call_records": True, "reference_blocks": True, "no_calls": False,
        "structural_observations": True, "fragment_depth": False, "supplemental_calls": False,
    }
    assert verify()["intake_source"]["availability"] == "present_unverified"
    Path(files[0]["path"]).unlink()
    active = context.describe_context()["active_genome_index"]
    assert active["intake_source"]["availability"] == "partial"
    assert active["intake_source"]["available_count"] == 2
    for m in files[1:]:
        Path(m["path"]).unlink()
    result = verify()
    assert result["intake_source"]["availability"] == "offline"
    assert result["record_counts"]["reference_block"] == 1
    assert result["structural_observations"] == 3
    with pytest.raises(OperationError) as error:
        extract()
    assert error.value.details["reason"] == "original_bytes_not_retained"


@pytest.mark.parametrize("multi", [False, True])
def test_complete_preserves_exact_bytes_across_sessions_without_reopening_files(monkeypatch, multi):
    files = delivery() if multi else delivery()[:1]
    expected = originals(files)
    response = publish(group(*files) if multi else files[0]["path"], storage_mode="complete")
    public = present_result("genomi.parse_source", response)
    assert public["preservation"]["original_bytes"] == "verified"
    assert public["preservation"]["archive"]["logical_bytes"] == sum(map(len, expected.values()))
    assert public["active_genome_index"]["storage_mode"] == "complete"
    assert originals(files) == expected
    for m in files:
        Path(m["path"]).unlink()
    run = context.active_agi_record()
    key = run["agi_archive_sha256"]
    assert context.require_registered_agi_revision(run)["agi_archive_sha256"] == key
    monkeypatch.setenv("GENOMI_SESSION_ID", "different")
    with pytest.raises(OperationError) as error:
        call_operation("active_genome_index.verify_integrity", {"agi_snapshot_id": run["agi_snapshot_id"]})
    assert error.value.details["reason"] == "approved_active_snapshot_required"
    context.approve_agi_access(agi_id=run["agi_id"])
    check = verify()
    assert check["original_bytes"] == "verified"
    assert "extract_originals" in check["offline_operations"]
    assert check["backup"]["export_scope"] == "analysis_and_archive"
    assert check["backup"]["verification"] == "not_checked"
    assert check["requires_archive"] == ["byte_exact_recovery", "reparse"]
    assert check["not_supplied"] == ["sequencing_reads"]
    summary = call_operation("active_genome_index.summarize", {})["preservation"]
    assert summary["original_bytes"] == "not_checked"
    assert summary["input_scope"] == check["input_scope"]
    assert check["intake_source"]["availability"] == "offline"
    assert extract()["verified_source_count"] == len(expected)
    assert files_in("rehydrated") == expected
    with pytest.raises(OperationError) as error:
        extract()
    assert error.value.details["reason"] == "agi_archive_destination_occupied"
    assert files_in("rehydrated") == expected


@pytest.mark.parametrize("multi", [False, True])
def test_cached_archive_preserves_first_delivery_layout_when_files_are_renamed(multi):
    files = delivery() if multi else delivery()[:1]
    expected = originals(files)
    publish(group(*files) if multi else files[0]["path"], storage_mode="complete")
    original = context.active_agi_record()
    path = Path(files[0]["path"])
    files[0]["path"] = str(path.rename(path.with_name("renamed.vcf")))
    again = publish(group(*reversed(files)) if multi else files[0]["path"], storage_mode="complete")
    assert selected() == original["agi_snapshot_id"]
    assert context.active_agi_record()["agi_archive_sha256"] == original["agi_archive_sha256"]
    assert again["preservation"]["archive"]["reused"] is True
    assert verify()["original_bytes"] == "verified"
    assert extract()["verified_source_count"] == len(files)
    assert files_in("rehydrated") == expected


def test_same_calls_under_two_names_are_counted_once_and_both_files_recover():
    calls, cnv, _ = delivery()
    alias = Path("second-name.vcf").resolve()
    alias.write_bytes(Path(calls["path"]).read_bytes())
    files = [calls, cnv, {**calls, "path": str(alias)}]
    expected = originals(files)
    receipt = publish(group(*files), storage_mode="complete")["preservation"]
    assert receipt["original_count"] == 2
    assert receipt["archive"]["source_count"] == 3
    assert verify()["record_counts"]["reference_block"] == 1
    assert extract()["verified_source_count"] == len(expected)
    assert files_in("rehydrated") == expected


@pytest.mark.parametrize("mode", ["compact", "complete"])
def test_duplicate_input_cannot_be_identified_as_two_distinct_mates(mode):
    r1 = Path("lane.1.fq").resolve()
    r2 = r1.with_name("lane.2.fq")
    r1.write_text("@pair\nACGT\n+\nIIII\n")
    r2.write_bytes(r1.read_bytes())
    reference = r1.with_name("reference.fa")
    reference.write_text(">1\n" + "ACGT" * 300 + "\n")
    with pytest.raises(OperationError) as error:
        publish(str(r1), storage_mode=mode, genome_build="GRCh38", reference_fasta=str(reference))
    assert (error.value.details or {}).get("reason", str(error.value)) == "duplicate_member_role_mismatch"
    assert not context.load_registry().get("agis")


def test_reference_continuation_cannot_publish_an_aborted_archive(monkeypatch):
    from genomi.runtime import background_jobs
    from tests.test_reference_pass import _write_gvcf

    source = Path("example.g.vcf").resolve()
    _write_gvcf(source)
    publish(str(source), storage_mode="complete", parallel_workers=1)
    original = selected()
    pending = []

    def defer(name, params):
        pending.append((name, params))
        return {"job_id": "pending-reference"}

    def interrupted(*args, **kwargs):
        raise archive.ArchiveError("agi_archive_file_changed")

    with monkeypatch.context() as detached:
        detached.setattr(background_jobs, "background_enabled", lambda: True)
        detached.setattr(background_jobs, "start_operation_job", defer)
        detached.setattr(archive, "capture", interrupted)
        with pytest.raises(OperationError) as error:
            publish(str(source), storage_mode="complete", parallel_workers=1, force=True)
        assert error.value.details["reason"] == "agi_archive_file_changed"
    assert len(pending) == 1
    call_operation(*pending[0])
    assert selected() == original
    assert verify()["original_bytes"] == "verified"
    retry = publish(str(source), storage_mode="complete", parallel_workers=1)
    assert retry["preservation"]["analysis_snapshot"] == "ready"
    assert selected() != original
    assert verify()["record_counts"]["reference_block"] > 0


def test_archive_after_intake_requires_exact_membership_then_extends_offline():
    a, b, c = delivery()
    expected = originals((a, b, c))
    publish(group(a, b))
    parent = selected()
    with pytest.raises(OperationError) as error:
        append(parent, c, storage_mode="complete")
    assert error.value.details["reason"] == "complete_parent_archive_required"
    with pytest.raises(OperationError) as error:
        operation("archive_originals", sources=[a["path"], c["path"]], confirmed_by_user=True)
    assert error.value.details["reason"] == "archive_membership_mismatch"
    assert verify()["storage_mode"] == "compact"
    result = operation("archive_originals", sources=[a["path"], b["path"]], confirmed_by_user=True)
    assert result["archive"]["source_count"] == 2
    parent_key = context.active_agi_record()["agi_archive_sha256"]
    for m in (a, b):
        Path(m["path"]).unlink()
    request = {"source": {**group(c), "base_agi_snapshot_id": parent}, "storage_mode": "complete"}
    job_digest = operation_params_digest("genomi.parse_source", request)
    appended = append(parent, c, storage_mode="complete")
    assert appended["preservation"]["archive"]["source_count"] == 3
    assert operation_params_digest("genomi.parse_source", request) == job_digest
    Path(c["path"]).unlink()
    assert verify()["structural_observations"] == 3
    extract()
    assert files_in("rehydrated") == expected
    assert archive.audit(parent_key)["source_count"] == 2
    assert collect()["referenced_manifest_count"] == 2


def test_archive_and_snapshot_corruption_fail_independently():
    source = delivery()[0]["path"]
    publish(source, storage_mode="complete")
    run = context.active_agi_record()
    key = run["agi_archive_sha256"]
    path = next(p for name, p in archive.iter_objects(key) if name != key)
    path.chmod(0o600)
    path.write_bytes(b"damaged")
    with pytest.raises(OperationError) as error:
        verify()
    assert error.value.code == "agi_preservation_failed"
    assert error.value.details["analysis_snapshot"] == "verified"
    assert error.value.details["original_bytes"] == "failed"
    with pytest.raises(OperationError):
        extract()
    assert not Path("rehydrated").exists()
    assert Path(source).is_file()
    assert context.describe_context()["active_genome_index"]["digitized"]


def test_optional_cleanup_keeps_history_shared_blocks_and_external_originals():
    calls, cn, _ = delivery()
    publish(calls["path"], storage_mode="complete")
    parent = context.active_agi_record()
    append(selected(), cn, storage_mode="complete")
    orphan = vcf("loose.vcf", "1 100 . T C . PASS . GT 1/1")
    p = Path(orphan["path"])
    archive.capture([(p, hashlib.sha256(p.read_bytes()).hexdigest())])
    preview = collect()
    assert preview["unreferenced_object_count"] == 2
    assert preview["removed_bytes"] == 0
    actual = collect(dry_run=False)
    assert actual["removed_bytes"] == preview["unreferenced_bytes"]
    assert archive.audit(parent["agi_archive_sha256"])["status"] == "verified"
    assert verify()["archive"]["source_count"] == 2
    assert p.is_file()
    assert collect()["unreferenced_bytes"] == 0


def test_missing_or_corrupt_registry_never_licenses_cleanup():
    publish(delivery()[0]["path"], storage_mode="complete")
    home = Path("home")
    objects = list((home / ".agi-archive").rglob("*"))
    (home / "registry.json").write_text(json.dumps({}))
    with pytest.raises(OperationError):
        collect(dry_run=False)
    assert all(p.exists() for p in objects)


@pytest.mark.parametrize("append_first", [False, True])
def test_confirmed_registered_originals_follow_prior_moves_and_approved_parents(append_first):
    from tests.test_agi_originals import move

    first, second, _ = delivery()
    expected = originals((first, second))
    if append_first:
        publish(first["path"])
        assert move(first["path"])["moved_count"] == 1
        append(selected(), second)
        assert move(second["path"])["moved_count"] == 1
    else:
        publish(group(first, second))
        assert move(first["path"], second["path"])["moved_count"] == 2
    inventory = verify()["intake_source"]
    assert inventory["availability"] == "present_unverified"
    assert inventory["available_count"] == inventory["registered_path_count"] == 2
    receipt = operation("archive_originals", sources="registered_originals", confirmed_by_user=True)
    assert receipt["archive"]["source_count"] == 2
    assert verify()["original_bytes"] == "verified"
    extract()
    assert files_in("rehydrated") == expected


def test_implicit_archive_does_not_read_unapproved_parent(monkeypatch):
    first, second, _ = delivery()
    publish(first["path"])
    append(selected(), second)
    snapshot = context.active_agi_record()
    monkeypatch.setenv("GENOMI_SESSION_ID", "child-only")
    context.approve_agi_access(agi_id=snapshot["agi_id"])
    inventory = verify()["intake_source"]
    assert inventory["availability"] == "partial"
    assert inventory["registered_path_count"] == 1
    Path(second["path"]).unlink()
    assert verify()["intake_source"]["availability"] == "inventory_unavailable"
    with pytest.raises(OperationError) as blocked:
        operation("archive_originals", sources="registered_originals", confirmed_by_user=True)
    assert blocked.value.details["reason"] == "approved_parent_snapshot_required"


def test_mixed_read_members_preserve_separate_track_and_panel_scopes():
    from types import SimpleNamespace

    from genomi.runtime.context.agi_retention import assessment

    members = [
        {"member": 0, "format": "cram", "role": "alignment"},
        {"member": 1, "format": "fastq", "role": "reads_1"},
        {"member": 2, "format": "fastq", "role": "reads_2"},
    ]
    reader = SimpleNamespace(readiness={"agi_sample_count": 1}, agi_member_sources=lambda: members)
    evidence = {
        "genome_tracks": [
            {"member": 0, "state": "observed", "covered_positions": 202, "exceptional_examples": 2},
            {"member": 1, "state": "missing_aligner"},
        ],
        "read_panels": [{"member": 1, "mate": 2, "retained_pair_links": 5,
                         "repeat": {"state": "observed"}, "allele_count": 12}],
    }
    report = assessment(reader, "multi", evidence, mode="compact", verified_originals=False)
    aligned, pair = report["input_scope"]
    assert aligned["genome_track"] == "observed"
    assert pair == {
        "member": 1, "format": "fastq", "scope": "derived_observations",
        "genome_track": "missing_aligner", "cftr_repeat": "observed",
        "targeted_reads": "bounded_examples", "screen_targets": 12,
    }
    assert {"inspect_reads", "review_retained_targets", "query_retained_position_counts"} <= set(
        report["offline_operations"]
    )
    assert "realign_all_available_reads" in report["requires_external_originals"]
