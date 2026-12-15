"""Combined intake contract on synthetic data only."""

import gzip
import json
import os
from pathlib import Path
import shutil

import pytest

from genomi.active_genome_index.reader import open_reader, ActiveGenomeIndexNeed
from genomi.active_genome_index.source_intake import load_multi_source, parse_source
from genomi.active_genome_index.source_intake.arrays import SUPPORTED_CONSUMER_ARRAY_FORMATS
from genomi.interfaces.presentation import present_result
from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin
from genomi.operations import call_operation
from genomi.runtime import context
from genomi.operations.registry.errors import OperationError
from tests.test_multi_alignment import alignments


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "combined-test")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.chdir(tmp_path)


def vcf(name, *records, sample="synthetic", build="GRCh38"):
    path = Path(name)
    path.write_text(
        f"##fileformat=VCFv4.2\n##reference={build}\n##source=Sequencing.com\n"
        f"#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t{sample}\n"
        + "".join(row.replace(" ", "\t") + "\n" for row in records)
    )
    return {"path": str(path.resolve())}


def group(*members, confirmed=True):
    return {"members": list(members), "confirm_same_sample": confirmed}


def opened(result):
    return open_reader(result["outputs"]["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE)


def delivery():
    return (
        vcf("calls.vcf", "chr1 1 . A . . PASS END=100 GT:DP:GQ:MIN_DP 0/0:29:0:18"),
        vcf("cn.vcf", "1 1 . A . . PASS END=40 GT:CN ./.:2", "1 41 . A <CN0> . PASS END=50 GT:CN 0/1:1"),
        vcf("events.vcf", "chr1 70 sv A <DEL> . PASS END=78;SVTYPE=DEL;CIPOS=-1,1 GT 0/1"),
    )


def test_segments_exclude_only_actual_event_overlaps_and_survive_source_removal():
    files = delivery()
    result = parse_source(group(*files))
    agi = opened(result)
    assert agi.complete
    assert [m["record_count"] for m in result["members"]] == [2, 1, 1]
    repeated = parse_source(group(*reversed(files), files[1]))
    assert opened(repeated).summary()["metadata"]["agi_snapshot_id"] == agi.summary()["metadata"]["agi_snapshot_id"]
    assert load_multi_source(Path(result["source"]))["confirm_same_sample"]
    with pytest.raises(ValueError, match="sample_identity_confirmation_required"):
        parse_source(group(*files, confirmed=False))
    for m in files:
        Path(m["path"]).unlink()
    calls = agi.classify_site_calls([("1", pos) for pos in [5, 41, 69, 79]])
    assert [c["state"] for c in calls] == ["called", "overlapping_variant", "overlapping_variant", "called"]
    observed = agi.multi_evidence("chr1", 45, 74)
    assert [row["event_type"] for row in observed["structural_observations"]] == ["CNV", "DEL"]
    assert observed["structural_observations"][0]["metrics"]["CN"] == "1"
    assert agi.classify_reference_intervals([("1", 30, 60)])[0]["state"] == "overlapping_variant"


def test_owner_and_grant_survive_rejection_and_previous_revision_is_preserved():
    a, b, c = delivery()
    def publish(source, nickname):
        return call_operation("genomi.parse_source", dict(source=source, user_nickname=nickname))
    original = publish(a["path"], "case")
    before = original["active_genome_index"]["agi_id"]
    with pytest.raises(OperationError) as blocked:
        publish(group(a, b, c), "other")
    assert blocked.value.details["reason"] == "member_owner_mismatch"
    assert context.describe_context()["active_agi_id"] == before
    result = publish(group(a, b, c), "case")
    assert result["status"] == "completed"
    selected = context.describe_context()
    assert selected["active_agi_id"] != before and context.find_agi(before)
    assert selected["active_genome_index_registry"]["known_agi_count"] == 2
    assert len(call_operation("active_genome_index.summarize", {})["combined_evidence"]["members"]) == 3
    observed = call_operation("active_genome_index.classify_region_callability", {"region": "1:41-80"})
    assert len(observed["combined_evidence"]["structural_observations"]) == 2
    public = present_result("genomi.parse_source", result)
    assert all(s not in json.dumps(public) for s in ("synthetic", "events.vcf", os.getcwd()))
    context.revoke_agi_access()
    with pytest.raises(OperationError):
        call_operation("active_genome_index.summarize", {})


@pytest.mark.parametrize("sample,build,reason", [
    ("other", "GRCh38", "sample_id_mismatch"),
    ("synthetic", "GRCh37", "genome_build_mismatch"),
])
def test_same_prefix_and_confirmation_cannot_override_mismatch(sample, build, reason):
    a = vcf("delivery.a", "1 23 . A T . PASS . GT:DP:GQ 0/1:30:40")
    b = vcf("delivery.b", "1 42 . A G . PASS . GT:DP:GQ 1/1:30:40", sample=sample, build=build)
    with pytest.raises(ValueError, match=reason):
        parse_source(group(a, b))
    assert not context.describe_context().get("active_agi_id")


def test_identical_label_discordant_genotypes_block_even_confirmed():
    a = vcf("a", "1 30 . A T . PASS . GT:DP:GQ 0/1:30:40")
    b = vcf("b", "1 30 . A T . PASS . GT:DP:GQ 1/1:30:40")
    with pytest.raises(ValueError, match="sample_fingerprint_mismatch"):
        parse_source(group(a, b))


def test_merged_small_calls_deduplicate_and_preserve_provenance():
    row = "1 30 . A T . PASS . GT:DP:GQ 0/1:30:40"
    a = vcf("one", row, "1 51 . T G . PASS . GT:DP:GQ 1/1:30:40")
    b = vcf("two", row, "1 55 . C G . PASS . GT:DP:GQ 1/1:30:40")
    agi = opened(parse_source(group(a, b)))
    assert [x["pos"] for x in agi.query_region("1", 1, 99)] == [30, 51, 55]
    assert len(agi.multi_evidence("1", 30, 30)["supplemental_calls"]) == 1
    assert agi.summary()["stats"]["total_records"] == 3


@pytest.mark.skipif(not shutil.which("bcftools") or not shutil.which("samtools"), reason="native alignment tools")
def test_combined_bam_cram_and_vcf_never_sum_replicate_depth(tmp_path):
    fasta, bam, cram = alignments(tmp_path)
    a = vcf("calls", "1 201 . A G . PASS . GT:DP:GQ 0/1:30:60")
    agi = opened(parse_source(group(a, {"path": str(bam)}, {"path": str(cram)}), reference_fasta=fasta))
    data = agi.multi_evidence("1", 101, 115)
    assert [x["depth"] for x in data["alignment_depth"]] == [24, 24]
    alignment_members = [m for m in data["members"] if m["role"] == "alignment"]
    assert alignment_members[1]["shared_depth_member"] == alignment_members[0]["member"]
    assert len({x["member"] for x in data["alignment_depth"]}) == 2
    assert len(agi.query_region("1", 101, 120)) == 1


@pytest.mark.parametrize("fmt", [*sorted(SUPPORTED_CONSUMER_ARRAY_FORMATS), "genome"])
def test_combined_exports_supply_assayed_sites(tmp_path, fmt):
    cases = ActiveGenomeIndexContractFixtureMixin()._source_cases()
    writer = next(w for case, kind, w in cases if kind == fmt and (case.endswith("_zip") or case == "genome"))
    export = writer(tmp_path / "source")
    a = vcf("a", "1 5 . A G . PASS . GT:DP:GQ 0/1:30:40", build="GRCh37")
    agi = opened(parse_source(group(a, {"path": str(export)}), genome_build="GRCh37"))
    assert [r["state"] for r in agi.classify_site_calls([("1", p) for p in (5, 100, 101)])] == [
        "called", "low_quality_call" if fmt == "genome" else "called", "no_record",
    ]


@pytest.mark.parametrize("reverse", [True, False])
def test_mixed_vcf_keeps_events_separate(reverse):
    rows = ["1 20 . A T . PASS . GT:DP:GQ 0/1:30:50", "1 35 . A <DEL> . PASS END=60 GT 0/1"]
    a = vcf("mixed.vcf", *(rows[::-1] if reverse else rows))
    b = vcf("b.vcf", "1 70 . A G . PASS . GT:DP:GQ 0/1:20:50")
    agi = opened(parse_source(group(a, b)))
    assert [r["pos"] for r in agi.query_region("1", 1, 80)] == [20, 70]
    assert agi.multi_evidence("1", 50, 50)["structural_observations"][0]["event_type"] == "DEL"


@pytest.mark.skipif(not shutil.which("bcftools") or not shutil.which("samtools"), reason="native alignment tools")
def test_delivery_with_paired_fastq_and_cram(tmp_path):
    reference, _, cram = alignments(tmp_path)
    pair = []
    for i, seq in enumerate(["A" * 10 + "G" + "A" * 9, "T" * 9 + "C" + "T" * 10], 1):
        path = tmp_path / f"lane.{i}.fq.gz"
        path.write_bytes(gzip.compress(f"@pair/{i}\n{seq}\n+\n{'I'*20}\n".encode()))
        pair.append({"path": str(path)})
    files = group(*delivery(), {"path": str(cram)}, *pair)
    result = parse_source(files, reference_fasta=reference)
    assert len(result["members"]) == 6
    reads = next(m for m in result["members"] if m["role"] == "reads_1")
    assert reads["read_comparison"]["relationship"] == "verified_subset"
    assert reads["read_comparison"]["compared_read_count"] == 2
    data = opened(result).multi_evidence("1", 1, 120)
    assert len(data["structural_observations"]) == 3
    assert [r["depth"] for r in data["alignment_depth"]] == [1, 24]
    path.write_bytes(gzip.compress(f"@pair/2\n{'G'*20}\n+\n{'I'*20}\n".encode()))
    with pytest.raises(ValueError, match="aligned_read_sequence_mismatch"):
        parse_source(files, reference_fasta=reference)


def test_archive_ambiguity_and_modified_manifest_input():
    import zipfile

    a, b, c = delivery()
    with zipfile.ZipFile("two.zip", "w") as bundle:
        for member in (a, b):
            bundle.write(member["path"], Path(member["path"]).name)
    with pytest.raises(ValueError, match="ambiguous_genome_archive"):
        parse_source(group({"path": "two.zip"}, c))
    result = parse_source(group(a, b, c))
    file = Path(b["path"])
    stamp = file.stat().st_mtime_ns
    file.write_text(file.read_text().replace("synthetic", "different"))
    os.utime(file, ns=(stamp, stamp))
    with pytest.raises(ValueError, match="manifest_identity_changed"):
        load_multi_source(Path(result["source"]))
    with pytest.raises(ValueError, match="sample_id_mismatch"):
        parse_source(group(a, b, c))


@pytest.mark.skipif(not all(shutil.which(t) for t in ("samtools", "bwa-mem2", "bcftools")), reason="alignment tools")
def test_five_file_delivery_calls_paired_reads(tmp_path):
    import random

    reference = tmp_path / "reference.fa"
    sequence = "".join(random.Random(1729).choices("ACGT", k=3000))
    reference.write_text(">1\n" + sequence + "\n")
    pair = []
    for idx, read in enumerate((sequence[300:425], sequence[475:600][::-1].translate(str.maketrans("ACGT", "TGCA"))), 1):
        path = tmp_path / f"lane.{idx}.fq.gz"
        path.write_bytes(gzip.compress(f"@pair/{idx}\n{read}\n+\n{'I'*125}\n".encode()))
        pair.append({"path": str(path)})
    result = parse_source(group(*delivery(), *pair), reference_fasta=reference)
    assert len(result["members"]) == 5
    data = opened(result).multi_evidence("1", 1, 600)
    assert [(r["pos"], r["end"]) for r in data["alignment_depth"]] == [(301, 425), (476, 600)]


def test_structural_overlap_explains_why_a_covered_marker_is_unresolved():
    from genomi.capabilities.health_markers.genotyping import observe_marker, NO_CALL

    agi = opened(parse_source(group(*delivery())))
    marker = {"locus": {"GRCh38": {"chrom": "1", "pos": 74, "ref": "A"}},
              "effect_allele": "G", "other_allele": "A"}
    call = observe_marker(agi, marker, genome_build="GRCh38", reference_fasta=None)
    assert call["call_state"] == NO_CALL
    assert call["limitation"] == "overlapping_variant"
