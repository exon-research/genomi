"""Offline append and deterministic rejection of unrelated or ambiguous inputs."""

import hashlib
from pathlib import Path
import shutil

import pysam

import pytest

from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context
from tests.test_agi_originals import publish
from tests.test_multi_intake import delivery, group, vcf


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "append")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.chdir(tmp_path)


def append(snapshot, *members, confirmed=True, **params):
    return publish({**group(*members, confirmed=confirmed), "base_agi_snapshot_id": snapshot}, **params)


def selected():
    return context.active_agi_record()["agi_snapshot_id"]


def reader():
    run = context.active_agi_record()
    return open_reader(run["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE,
                       expected_artifact_sha256=run["agi_artifact_sha256"], expected_snapshot_id=selected())


def test_append_cn_then_sv_while_every_prior_original_is_offline():
    calls, cn, sv = delivery()
    publish(calls["path"])
    first = context.active_agi_record()
    previous = Path(first["agi_path"])
    Path(calls["path"]).unlink()
    second = append(selected(), cn)
    assert second["inherited_member_count"] == 1
    intermediate = context.active_agi_record()
    Path(cn["path"]).unlink()
    Path(intermediate["agi_intake_source_path"]).unlink()
    third = append(selected(), sv)
    assert third["inherited_member_count"] == 2
    Path(sv["path"]).unlink()
    assert len(context.active_agi_record()["agi_member_digests"]) == 3
    assert context.active_agi_record()["agi_parent_snapshot_id"] == intermediate["agi_snapshot_id"]
    assert hashlib.sha256(previous.read_bytes()).hexdigest() == first["agi_artifact_sha256"]
    assert context.find_agi(first["agi_id"])["agi_snapshot_id"] == first["agi_snapshot_id"]
    agi = reader()
    assert [row["event_type"] for row in agi.multi_evidence("1", 45, 74)["structural_observations"]] == ["CNV", "DEL"]
    positions = [("1", n) for n in [5, 41, 69, 79]]
    assert [r["state"] for r in agi.classify_site_calls(positions)] == [
        "called", "overlapping_variant", "overlapping_variant", "called",
    ]
    publish(group(*delivery()))
    assert reader().classify_site_calls(positions) == agi.classify_site_calls(positions)


def test_append_conflicting_person_duplicate_wrong_build_unapproved_and_sparse():
    calls, cn, _ = delivery()
    publish(calls["path"])
    original = selected()
    for new, confirmed, reason in [
        (calls, True, "member_already_indexed"),
        (cn, False, "sample_identity_confirmation_required"),
        (vcf("other.vcf", "1 10 . A C . PASS . GT 1/1", sample="elsewhere"), True, "sample_id_mismatch"),
        (vcf("old.vcf", "1 10 . A C . PASS . GT 1/1", build="GRCh37"), True, "genome_build_mismatch"),
    ]:
        with pytest.raises(OperationError) as raised:
            append(original, new, confirmed=confirmed)
        assert raised.value.details["reason"] == reason
        assert selected() == original
    context.revoke_agi_access()
    with pytest.raises(OperationError) as raised:
        append(original, cn)
    assert raised.value.details["reason"] == "approved_active_snapshot_required"
    assert selected() == original


def test_each_prior_member_fingerprint_is_checked_on_further_append():
    first = vcf("first.vcf", "1 11 rs11 A T 90 PASS . GT:DP:GQ 0/1:20:95")
    second = vcf("second.vcf", "1 51 rs51 T C 90 PASS . GT:DP:GQ 0/1:20:95")
    publish(group(first, second))
    for f in (first, second):
        Path(f["path"]).unlink()
    original = selected()
    for pos, ref, alt in [(11, "A", "T"), (51, "T", "C")]:
        mismatch = vcf("third.vcf", f"1 {pos} rs{pos} {ref} {alt} 90 PASS . GT:DP:GQ 1/1:20:95")
        with pytest.raises(OperationError) as error:
            append(original, mismatch)
        assert error.value.details["reason"] == "sample_fingerprint_mismatch"
        assert selected() == original
    new = vcf("third.vcf", "1 75 rs75 A G 90 PASS . GT:DP:GQ 1/1:20:95")
    append(original, new)
    assert all(reader().query_rsid(rs) for rs in ["rs11", "rs51", "rs75"])
    assert reader().multi_evidence()["identity_check"]["comparison_count"] == 2


def test_append_requires_selected_owner_and_base_identity():
    calls, cn, _ = delivery()
    publish(calls["path"])
    original = selected()
    with pytest.raises(OperationError) as error:
        call_operation("genomi.parse_source", {
            "source": {**group(cn), "base_agi_snapshot_id": original}, "user_nickname": "another",
        })
    assert error.value.details["reason"] == "member_owner_mismatch"
    assert selected() == original
    append(original, cn)
    child = selected()
    with pytest.raises(OperationError) as error:
        append(original, cn)
    assert error.value.details["reason"] == "approved_active_snapshot_required"
    assert selected() == child


@pytest.mark.parametrize("block_first", [False, True])
def test_incoming_reference_disagreement_preserves_both_flanks(block_first):
    block = delivery()[0]
    snp = vcf("snp.vcf", "1 55 rs55 A G 90 PASS . GT:DP:GQ 0/1:30:57")
    first, second = (block, snp) if block_first else (snp, block)
    publish(first["path"])
    Path(first["path"]).unlink()
    append(selected(), second)
    calls = reader().classify_site_calls([("1", p) for p in (30, 55, 80)])
    assert [call["state"] for call in calls] == ["called", "conflicting_calls", "called"]
    assert reader().classify_reference_intervals([("1", 54, 56)])[0]["state"] == "conflicting_calls"


@pytest.mark.parametrize("index", [1, 2])
def test_standalone_structural_then_reference_track(index):
    files = delivery()
    first = files[index]
    publish(first["path"])
    Path(first["path"]).unlink()
    append(selected(), files[0])
    region = reader().multi_evidence("1", 1, 100)
    assert region["members"][0]["role"] == ("copy_number" if index == 1 else "structural")
    assert region["structural_observations"][-1]["event_type"] == ("CNV" if index == 1 else "DEL")
    calls = reader().classify_site_calls([("1", p) for p in (5, 45 if index == 1 else 70, 81)])
    assert [call["state"] for call in calls] == ["called", "overlapping_variant", "called"]


def test_empty_primary_fingerprint_stays_empty_across_multiple_appends():
    first = vcf("first.vcf", "1 11 . A T . PASS . GT:DP:GQ 0/1:20:0")
    rows = [f"{c} {i * 1000000} . A T . PASS . GT:DP:GQ 0/{i % 2}:20:70"
            for c in range(1, 4) for i in range(1, 41)]
    second = vcf("second.vcf", *rows)
    third = vcf("third.vcf", *(row.replace(":20:70", ":27:82") for row in rows))
    publish(first["path"])
    append(selected(), second)
    for m in (first, second):
        Path(m["path"]).unlink()
    previous = selected()
    with pytest.raises(OperationError) as error:
        append(previous, third, confirmed=False)
    assert error.value.details["reason"] == "sample_identity_confirmation_required"
    assert selected() == previous
    append(previous, third)
    check = reader().multi_evidence()["identity_check"]
    assert check["compared_site_count"] == 120
    assert check["confirmation_required_pair_count"] == 1


def test_reassign_keeps_one_owner_and_cannot_split_combined_inputs():
    first, second, _ = delivery()
    publish(first["path"])
    pinned = context.active_agi_record()
    assignment = {"nickname": "recipient", "agi_id": pinned["agi_id"]}
    call_operation("active_genome_index.assign_user_genome", assignment)
    owners = [u["nickname"] for u in context.load_registry()["users"].values() if pinned["agi_id"] in u["agi_ids"]]
    assert owners == ["recipient"]
    append(selected(), second, user_nickname="recipient")
    current = selected()
    with pytest.raises(OperationError, match="member_owner_mismatch"):
        call_operation("active_genome_index.assign_user_genome", {**assignment, "nickname": "another"})
    assert selected() == current


def test_unrelated_source_cannot_authorize_registered_snapshot(monkeypatch):
    calls, cn, _ = delivery()
    publish(calls["path"])
    parent = context.active_agi_record()
    monkeypatch.setenv("GENOMI_SESSION_ID", "different")
    with pytest.raises(OperationError, match="source_does_not_identify_snapshot"):
        call_operation("active_genome_index.assign_user_genome", {
            "nickname": "case", "agi_id": parent["agi_id"], "source": cn["path"],
        })
    assert context.active_accessible_agi_record() is None


@pytest.mark.skipif(not shutil.which("samtools") or not shutil.which("bcftools"), reason="native alignment tools")
def test_new_fastq_matches_offline_alignment_without_second_depth_or_reference(tmp_path):
    from tests.test_multi_alignment import alignments
    from tests.test_agi_preservation import verify

    reference, bam, cram = alignments(tmp_path)
    paired = tmp_path / "paired.bam"
    with pysam.AlignmentFile(str(bam), "rb") as source:
        with pysam.AlignmentFile(str(paired), "wb", template=source) as output:
            for row in source:
                if row.is_paired:
                    output.write(row)
    publish(str(paired), genome_build="GRCh38", reference_fasta=str(reference))
    for path in (paired, bam, cram, reference):
        path.unlink()
    items = []
    for i, sequence in enumerate(["A" * 10 + "G" + "A" * 9, "T" * 9 + "C" + "T" * 10], 1):
        path = tmp_path / f"lane.{i}.fq"
        path.write_text(f"@pair/{i}\n{sequence}\n+\n{'I' * 20}\n")
        items.append({"path": str(path)})
    result = append(selected(), *items, auto_reference_fasta=False)
    added = next(m for m in result["members"] if m["role"] == "reads_1")
    assert added["read_comparison"] == {"relationship": "same_reads", "member": 0, "compared_read_count": 2}
    assert result["preservation"]["retained_evidence"]["fragment_depth"]
    assert verify()["alignment_depth_runs"] == 1
    depth = reader().multi_evidence("1", 10, 50)["alignment_depth"]
    assert [r["depth"] for r in depth] == [1]
