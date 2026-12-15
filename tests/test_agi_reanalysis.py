"""Offline recomputation must keep the input snapshot available and independent."""

from pathlib import Path
import shutil
import gzip
import random
import zipfile

import pytest

from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context
from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin
from tests.test_agi_extension import append, reader, selected
from tests.test_agi_originals import publish
from tests.test_agi_preservation import operation, verify, extract, files_in, originals, isolated as isolated
from tests.test_multi_alignment import alignments
from tests.test_multi_intake import delivery, group


def reanalyze(**options):
    before = context.active_agi_record()
    result = operation("reanalyze", confirmed_by_user=True, **options)
    assert result["status"] == "completed"
    assert before["agi_snapshot_id"] == result["agi_parent_snapshot_id"]
    assert selected() == result["agi_snapshot_id"] != before["agi_snapshot_id"]
    assert context.find_agi(before["agi_id"])["agi_artifact_sha256"] == before["agi_artifact_sha256"]
    assert context.active_agi_record()["agi_archive_sha256"] == before["agi_archive_sha256"]
    assert verify()["intake_source"]["availability"] == "no_local_paths"
    return result


def test_verified_archive_recomputes_group_on_a_new_device(tmp_path, monkeypatch):
    files = delivery()
    expected = originals(files)
    publish(group(*files), storage_mode="complete")
    for m in files:
        Path(m["path"]).unlink()
    backup = str(tmp_path / "incoming.agi")
    exported = operation("export_backup", confirmed_by_user=True, destination=backup)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "second"))
    call_operation("active_genome_index.restore_backup", {
        "backup": backup, "sha256": exported["sha256"], "user_nickname": "case", "confirmed_by_user": True,
    })
    positions = [("1", p) for p in (20, 42, 73, 85)]
    expected_calls = reader().classify_site_calls(positions)
    result = reanalyze()
    assert result["structural_observations"] == 3
    assert reader().classify_site_calls(positions) == expected_calls
    extract()
    assert files_in("rehydrated") == expected
    saved = operation("export_backup", confirmed_by_user=True, destination=str(tmp_path / "new.agi"))
    assert saved["includes_archive"]


def test_compact_reanalysis_is_explicitly_unavailable():
    publish(delivery()[0]["path"])
    prior = selected()
    with pytest.raises(OperationError) as error:
        operation("reanalyze", confirmed_by_user=True)
    assert error.value.details["reason"] == "original_bytes_not_retained"
    assert selected() == prior


@pytest.mark.parametrize("case,fmt,write", ActiveGenomeIndexContractFixtureMixin()._source_cases())
def test_rebuild_supported_callsets_and_arrays(case, fmt, write, tmp_path):
    raw = write(tmp_path / case)
    publish(str(raw), genome_build="GRCh37", storage_mode="complete")
    if raw.is_dir():
        shutil.rmtree(raw)
    else:
        raw.unlink()
    expected = reader().classify_site_calls([("1", 100), ("1", 101)])
    reanalyze()
    assert context.active_agi_record()["agi_source_format"] == fmt
    assert reader().classify_site_calls([("1", 100), ("1", 101)]) == expected


@pytest.mark.skipif(not shutil.which("bcftools") or not shutil.which("samtools"), reason="native callers")
@pytest.mark.parametrize("fmt", ["bam", "cram", "multi"])
def test_rebuild_archived_alignments_checks_reference_and_depth(tmp_path, fmt):
    fasta, bam, cram = alignments(tmp_path)
    source = group(*delivery(), {"path": str(cram)}) if fmt == "multi" else str(bam if fmt == "bam" else cram)
    publish(source, storage_mode="complete", reference_fasta=str(fasta), genome_build="GRCh38")
    bam.unlink()
    cram.unlink()
    if fmt == "multi":
        for m in source["members"][:-1]:
            Path(m["path"]).unlink()
    original = selected()
    bad = tmp_path / "other.fa"
    bad.write_text(">1\n" + "T" * 300 + "\n")
    with pytest.raises(OperationError) as error:
        operation("reanalyze", confirmed_by_user=True, reference_fasta=str(bad))
    assert error.value.details["reason"] == "reference_digest_mismatch"
    assert selected() == original
    assert reanalyze(reference_fasta=str(fasta))["alignment_depth_runs"] == 2


def _paired_reads(tmp_path):
    sequence = "".join(random.Random(1729).choices("ACGT", k=3000))
    reference = tmp_path / "ref.fa"
    reference.write_text(">1\n" + sequence + "\n")
    pair = []
    for i, read in enumerate((sequence[300:425], sequence[475:600][::-1].translate(str.maketrans("ACGT","TGCA"))), 1):
        path = tmp_path / f"lane.{i}.fq.gz"
        path.write_bytes(gzip.compress(f"@pair/{i}\n{read}\n+\n{'I' * len(read)}\n".encode()))
        pair.append(path)
    return reference, pair


@pytest.mark.skipif(not all(shutil.which(tool) for tool in ("samtools", "bcftools", "bwa-mem2")),
                    reason="native FASTQ pipeline")
@pytest.mark.parametrize("container", [False, True])
def test_read_archive_reanalysis_recreates_depth_after_input_loss(tmp_path, container):
    reference, pair = _paired_reads(tmp_path)
    paths = pair
    if container:
        packed = tmp_path / "bundle.zip"
        with zipfile.ZipFile(packed, "w") as archive:
            for item in pair:
                archive.write(item, f"nested/{item.name}")
                item.unlink()
        paths = [packed]
    content = {p.name: p.read_bytes() for p in paths}
    result = publish(str(paths[0]), storage_mode="complete", reference_fasta=str(reference), genome_build="GRCh38")
    assert result["preservation"]["archive"]["logical_bytes"] == sum(map(len, content.values()))
    assert result["storage"]["original_file_bytes"] == sum(map(len, content.values()))
    for path in paths:
        path.unlink()
    depth = reader().multi_evidence("1", 300, 600)["alignment_depth"]
    assert depth
    reanalyze(reference_fasta=str(reference))
    assert reader().multi_evidence("1", 300, 600)["alignment_depth"] == depth
    extract()
    assert files_in("rehydrated") == content


@pytest.mark.skipif(not all(shutil.which(tool) for tool in ("samtools", "bcftools", "bwa-mem2")),
                    reason="native FASTQ pipeline")
def test_five_file_delivery_matches_offline_append_and_reanalysis(tmp_path, monkeypatch):
    reference, pair = _paired_reads(tmp_path)
    callsets = []
    for file, tag in zip(delivery(), ("snp-indel.genome", "cnv", "sv"), strict=True):
        source = Path(file["path"])
        target = tmp_path / f"lane.{tag}.vcf.gz"
        target.write_bytes(gzip.compress(source.read_bytes()))
        source.unlink()
        callsets.append({"path": str(target)})
    reads = [{"path": str(read)} for read in pair]
    expected = originals(callsets + reads)
    options = {"reference_fasta": str(reference), "genome_build": "GRCh38"}
    direct = publish(group(*callsets, *reads), **options)
    assert direct["preservation"]["retained_evidence"]["fragment_depth"] is True
    assert direct["preservation"]["original_bytes"] == "not_retained"

    def observations():
        agi = reader()
        calls = agi.classify_site_calls([("1", p) for p in (5, 41, 69, 79)])
        evidence = agi.multi_evidence("1", 1, 600)
        depth = [{k: v for k, v in row.items() if k != "member"} for row in evidence["alignment_depth"]]
        return [c["state"] for c in calls], sorted(e["event_type"] for e in evidence["structural_observations"]), depth

    baseline = observations()
    assert baseline[0] == ["called", "overlapping_variant", "overlapping_variant", "called"]
    assert baseline[2]
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "staged"))
    publish(group(*callsets), storage_mode="complete")
    original = selected()
    for callset in callsets:
        Path(callset["path"]).unlink()
    assert verify()["intake_source"]["availability"] == "offline"
    extended = append(original, *reads, storage_mode="complete", **options)
    assert extended["inherited_member_count"] == 3
    assert extended["preservation"]["archive"]["source_count"] == 5
    for path in pair:
        path.unlink()
    assert verify()["original_count"] == 5
    assert observations() == baseline
    reanalyze(reference_fasta=str(reference))
    assert observations() == baseline
    assert extract()["verified_source_count"] == 5
    assert files_in("rehydrated") == expected
