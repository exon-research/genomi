"""Synthetic local originals, including failed or interrupted renames."""

import gzip
import json
import os
from pathlib import Path
import shutil

import pytest

from genomi.active_genome_index.source_intake import load_multi_source
from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context
from genomi.runtime.context import original_moves, agi_registry
from tests.test_multi_alignment import alignments
from tests.test_multi_intake import delivery, group, vcf


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "move-test")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.chdir(tmp_path)


def publish(source, **params):
    return call_operation("genomi.parse_source", {"source": source, "user_nickname": "case", **params})


def move(*paths, **params):
    return call_operation("active_genome_index.move_originals", {
        "sources": list(map(str, paths)),
        "agi_snapshot_id": context.active_agi_record()["agi_snapshot_id"],
        "confirmed_by_user": True, **params,
    })


def originals():
    path = Path(context.active_agi_record()["agi_intake_source_path"])
    return [Path(entry["path"]) for entry in load_multi_source(path)["members"]]


def test_move_retargets_single_and_combined_rebuilds_preserving_inodes_and_history(monkeypatch):
    files = delivery()
    paths = [Path(m["path"]) for m in files]
    single = publish(str(paths[0]))["active_genome_index"]["agi_id"]
    result = publish(group(*files))
    public = present_result("genomi.parse_source", result)
    storage = public["storage"]
    assert storage["original_file_bytes"] == sum(p.stat().st_size for p in paths)
    assert storage["agi_snapshot_bytes"] == Path(context.active_agi_record()["agi_path"]).stat().st_size
    assert storage["workspace_peak_bytes"] >= storage["agi_snapshot_bytes"]
    prompt = next(a for a in public["next_actions"]
                  if a.get("operation") == "active_genome_index.move_originals")
    assert prompt["choices"] == ["keep_in_place", "move_to_library"]
    assert prompt["original_count"] == 3
    ids = {p.name: p.stat().st_ino for p in paths}
    snapshot = context.active_agi_record()["agi_snapshot_id"]
    monkeypatch.setenv("GENOMI_SESSION_ID", "second")
    context.approve_agi_access(agi_id=single)
    monkeypatch.setenv("GENOMI_SESSION_ID", "move-test")
    moved = call_operation("genomi.invoke", {
        "tool": "active_genome_index.move_originals",
        "params": {**prompt["params"], "sources": list(map(str, paths)), "confirmed_by_user": True},
    })
    assert moved["moved_count"] == 3
    assert all(not p.exists() for p in paths)
    assert all(p.name not in json.dumps(moved) for p in paths)
    placed = originals()
    assert {p.name: p.stat().st_ino for p in placed} == ids
    assert all(p.parent.parent.name == original_moves.ORIGINALS for p in placed)
    assert context.active_agi_record()["agi_snapshot_id"] == snapshot
    current = Path(context.find_agi(single)["agi_intake_source_path"])
    assert current in placed
    monkeypatch.setenv("GENOMI_SESSION_ID", "second")
    assert agi_registry.find_agi_by_intake_source(paths[0]) is None
    assert agi_registry.find_agi_by_intake_source(current)["agi_id"] == single
    monkeypatch.setenv("GENOMI_SESSION_ID", "move-test")
    again = publish(group(*({"path": str(p)} for p in placed)))
    assert again["active_genome_index"]["agi_snapshot_id"] == snapshot
    assert all(a.get("action") != "ask_user" for a in again["next_actions"])
    call_operation("active_genome_index.remove", {
        "agi_ids": [single, context.active_agi_record()["agi_id"]], "confirmed_by_user": True,
    })
    assert {p.name: p.stat().st_ino for p in placed} == ids


def test_explicit_snapshot_paths_confirmation_and_access(tmp_path):
    path = Path(vcf("one.vcf", "1 10 . A C . PASS . GT 0/1")["path"])
    publish(str(path))
    linked = tmp_path / "symlink.vcf"
    linked.symlink_to(path)
    duplicate = tmp_path / "duplicate.vcf"
    duplicate.write_bytes(path.read_bytes())
    for target, params in [
        (linked, {}), (duplicate, {}), (path, {"confirmed_by_user": False}),
        (path, {"confirmed_by_user": "true"}), (path, {"agi_snapshot_id": "old"}),
    ]:
        with pytest.raises(OperationError):
            move(target, **params)
        assert path.is_file()
    context.revoke_agi_access()
    with pytest.raises(OperationError):
        move(path)
    assert path.is_file()


def test_capped_index_preserves_original():
    path = Path(vcf("capped.vcf", "1 10 . A C . PASS . GT 0/1", "1 15 . A G . PASS . GT 0/1")["path"])
    publish(str(path), max_records=1)
    with pytest.raises(OperationError):
        move(path)
    assert path.exists()


def test_rename_failure_reverses_batch_and_never_replaces(tmp_path, monkeypatch):
    files = delivery()
    paths = sorted(Path(m["path"]) for m in files)
    publish(group(*files))
    ids = [p.stat().st_ino for p in paths]
    rename = original_moves.rename_exclusive

    def fail_second(src, dst):
        if src == paths[1]:
            raise original_moves.MoveError("cross_device_move")
        return rename(src, dst)

    monkeypatch.setattr(original_moves, "rename_exclusive", fail_second)
    with pytest.raises(OperationError) as error:
        move(*paths)
    assert error.value.details["reason"] == "cross_device_move"
    assert [p.stat().st_ino for p in paths] == ids
    assert sorted(originals()) == paths
    other = tmp_path / "occupied"
    other.write_bytes(b"occupied")
    with pytest.raises(original_moves.MoveError, match="destination_occupied"):
        rename(paths[0], other)
    assert other.read_bytes() == b"occupied"
    paths[-1].write_bytes(b"unrelated")
    with pytest.raises(OperationError) as error:
        move(*paths)
    assert error.value.details["reason"] == "original_changed"
    assert [p.stat().st_ino for p in paths] == ids


@pytest.mark.parametrize("committed", [False, True])
def test_restart_recovers_batch(monkeypatch, committed):
    files = delivery()
    publish(group(*files))
    path = Path(files[0]["path"])
    identity = path.stat().st_ino
    with monkeypatch.context() as interrupted:
        def crash(home=None):
            if home is None and (Path(os.environ["GENOMI_HOME"]) / original_moves.JOURNAL).exists():
                raise InterruptedError

        interrupted.setattr(original_moves, "recover_original_moves", crash)
        if not committed:
            save = original_moves.atomic_write_private_json

            def interrupt_commit(target, state, **kwargs):
                if state.get("committed"):
                    raise InterruptedError
                save(target, state, **kwargs)

            interrupted.setattr(original_moves, "atomic_write_private_json", interrupt_commit)
        with pytest.raises(OperationError):
            move(path)
    found = next(p for p in originals() if p.name == path.name)
    assert found.stat().st_ino == identity
    assert (found != path) == committed


@pytest.mark.skipif(not all(shutil.which(t) for t in ("samtools", "bcftools")), reason="alignment tools")
def test_alignment_and_read_pair_relocation(tmp_path):
    reference, bam, cram = alignments(tmp_path)
    pair = []
    for i, seq in enumerate(["A" * 10 + "G" + "A" * 9, "T" * 9 + "C" + "T" * 10], 1):
        path = tmp_path / f"lane.{i}.fq.gz"
        path.write_bytes(gzip.compress(f"@pair/{i}\n{seq}\n+\n{'I'*20}\n".encode()))
        pair.append(path)
    files = group(*delivery(), *({"path": str(p)} for p in [cram, *pair]))
    publish(files, reference_fasta=str(reference))
    with pytest.raises(OperationError) as error:
        move(pair[0])
    assert error.value.details["reason"] == "read_pair_required"
    assert move(cram, *pair)["moved_count"] == 3
    assert len(originals()) == 6
    assert reference.exists() and bam.exists()


@pytest.mark.skipif(not all(shutil.which(t) for t in ("samtools", "bcftools")), reason="alignment tools")
def test_read_panel_identity_survives_reordering_and_binds_the_selection_method(tmp_path):
    reference, bam, _ = alignments(tmp_path)
    files = group(*delivery(), {"path": str(bam)})
    publish(files, reference_fasta=str(reference))
    manifest = Path(context.active_agi_record()["agi_intake_source_path"])
    data = json.loads(manifest.read_text())
    panel = data["read_panel"]
    assert panel["selection"] == "record_specific_alleles"
    expected = load_multi_source(manifest)
    data["read_panel"] = dict(reversed(list(panel.items())))
    manifest.write_text(json.dumps(data))
    assert load_multi_source(manifest) == expected

    data["read_panel"]["selection"] = "different_method"
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="manifest_identity_changed"):
        load_multi_source(manifest)
    with pytest.raises(OperationError) as error:
        move(bam)
    assert error.value.details["reason"] == "manifest_changed"
    assert bam.exists() and json.loads(manifest.read_text()) == data
    data["read_panel"] = {**panel, "unregistered_method": "future"}
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="invalid_read_panel_key"):
        load_multi_source(manifest)


def _export_cases():
    from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin
    return ActiveGenomeIndexContractFixtureMixin()._source_cases()


@pytest.mark.parametrize("case,fmt,writer", _export_cases(), ids=[item[0] for item in _export_cases()])
def test_registered_input_can_be_moved_and_rebuilt(tmp_path, case, fmt, writer):
    path = writer(tmp_path / "sample")
    inode = path.stat().st_ino
    result = publish(str(path), genome_build="GRCh37", parallel_workers=1)
    action = next(a for a in result["next_actions"] if a.get("operation") == "active_genome_index.move_originals")
    assert action["original_count"] == 1
    assert move(path)["moved_count"] == 1
    placed = Path(context.active_agi_record()["agi_intake_source_path"])
    assert placed.name == path.name and placed.stat().st_ino == inode
    assert publish(str(placed), genome_build="GRCh37", force=True, parallel_workers=1)["status"] == "completed"


@pytest.mark.parametrize("changed", [False, True])
def test_native_bgzf_uses_original_without_copy_and_protects_user_sidecar(tmp_path, changed):
    import pysam
    from genomi.active_genome_index.active_genome_index import create_active_genome_index, append_reference_pass
    from genomi.active_genome_index.canonical import canonical_paths_for_active_genome_index
    from tests.test_reference_pass import _write_gvcf

    plain = tmp_path / "test.g.vcf"
    _write_gvcf(plain)
    source = tmp_path / "test.g.vcf.gz"
    pysam.tabix_compress(str(plain), str(source))
    sidecar = Path(str(source) + ".gzi")
    sidecar.write_bytes(b"user-owned")
    index = tmp_path / "test.sqlite"
    create_active_genome_index(source, index, parallel_workers=1, defer_reference=True)
    work, offsets = canonical_paths_for_active_genome_index(index)
    assert work.samefile(source) and offsets.is_file()
    if changed:
        source.write_bytes(source.read_bytes() + b"changed")
        with pytest.raises(ValueError, match="reference_input_changed"):
            append_reference_pass(index, parallel_workers=1)
    else:
        assert append_reference_pass(index, parallel_workers=1)["active_genome_index_complete"]
        assert not os.path.lexists(work)
    assert source.is_file() and sidecar.read_bytes() == b"user-owned"


@pytest.mark.skipif(not all(shutil.which(t) for t in ("samtools", "bcftools", "minimap2")), reason="native tools")
@pytest.mark.parametrize("kind", ["bam", "cram", "fastq", "fastq_zip"])
def test_sequencing_originals(tmp_path, kind):
    import zipfile
    from tests.test_active_genome_index_sequencing_e2e import ActiveGenomeIndexSequencingE2ETests

    if kind in ("bam", "cram"):
        reference, bam, cram = alignments(tmp_path)
        paths = [bam if kind == "bam" else cram]
    else:
        fixture = ActiveGenomeIndexSequencingE2ETests()
        reference, pos, ref, alt, sequence = fixture._reference_and_variant(tmp_path)
        _, read = fixture._alt_read(sequence, pos=pos, alt=alt)
        r1 = fixture._write_fastq_pair(tmp_path, read)
        paths = [r1, r1.with_name(r1.name.replace("_R1_", "_R2_"))]
        if kind == "fastq_zip":
            archive = tmp_path / "reads.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                for item in paths:
                    bundle.write(item, item.name)
            paths = [archive]
    inode = paths[0].stat().st_ino
    options = dict(genome_build="GRCh37", reference_fasta=str(reference))
    result = publish(str(paths[0]), **options)
    assert result["status"] == "completed"
    assert result["next_actions"][-1]["original_count"] == len(paths)
    if kind == "fastq_zip":
        assert not Path(result["fastq"]["r1"]).exists()
        assert not Path(result["fastq"]["r2"]).exists()
    if len(paths) == 2:
        with pytest.raises(OperationError) as error:
            move(paths[0])
        assert error.value.details["reason"] == "read_pair_required"
    assert move(*paths)["moved_count"] == len(paths)
    placed = Path(context.active_agi_record()["agi_intake_source_path"])
    assert placed.stat().st_ino == inode
    assert publish(str(placed), force=True, **options)["status"] == "completed"


def test_move_checks_the_selected_manifest_at_commit_even_when_other_files_are_offline(monkeypatch):
    from genomi.runtime.context import agi_originals

    files = delivery()
    publish(group(*files))
    chosen, offline = [Path(m["path"]) for m in files[:2]]
    backup = offline.rename(offline.with_suffix(".offline"))
    manifest = Path(context.active_agi_record()["agi_intake_source_path"])
    registered = manifest.read_bytes()
    verify = agi_originals.source_content_sha256

    def modified_during_check(path):
        digest = verify(path)
        doc = json.loads(registered)
        doc["reference_digest"] = "f" * 64
        manifest.write_text(json.dumps(doc))
        return digest

    with monkeypatch.context() as temporary:
        temporary.setattr(agi_originals, "source_content_sha256", modified_during_check)
        with pytest.raises(OperationError) as error:
            move(chosen)
        assert error.value.details["reason"] == "manifest_changed"
    assert chosen.exists() and backup.exists()
    manifest.write_bytes(registered)
    assert move(chosen)["moved_count"] == 1
    backup.rename(offline)
    assert offline in originals() and not chosen.exists()


def test_same_original_shared_across_groups_moves_once():
    files = delivery()
    first = publish(group(*files[:2]))
    earlier = context.find_agi(first["active_genome_index"]["agi_id"])
    publish(group(*files))
    shared, other = [Path(m["path"]) for m in files[:2]]
    assert move(shared)["moved_count"] == 1
    placed = next(p for p in originals() if p.name == shared.name)
    previous = load_multi_source(Path(earlier["agi_intake_source_path"]))
    assert {Path(item["path"]) for item in previous["members"]} == {placed, other}
    assert other.exists() and Path(files[2]["path"]).exists()


def test_snapshot_tampering_blocks_move_before_first_rename():
    files = delivery()
    publish(group(*files))
    snapshot = Path(context.active_agi_record()["agi_path"])
    snapshot.chmod(0o600)
    with snapshot.open("ab") as handle:
        handle.write(b"tampered")
    with pytest.raises(OperationError):
        move(*(m["path"] for m in files))
    assert all(Path(m["path"]).exists() for m in files)


def test_revoke_during_digest_verification_cancels_move(monkeypatch):
    from genomi.runtime.context import agi_originals

    files = delivery()
    publish(group(*files))
    verify = agi_originals.source_content_sha256

    def revoked(path):
        context.revoke_agi_access()
        return verify(path)

    monkeypatch.setattr(agi_originals, "source_content_sha256", revoked)
    with pytest.raises(OperationError) as error:
        move(files[0]["path"])
    assert error.value.details["reason"] == "approved_active_snapshot_required"
    assert all(Path(m["path"]).exists() for m in files)
