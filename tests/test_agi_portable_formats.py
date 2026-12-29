"""A restored AGI must answer evidence queries without its original input format."""

from __future__ import annotations

from pathlib import Path
import random
import shutil

import pytest

from genomi.active_genome_index.identity import source_content_sha256
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.active_genome_index.source_intake import projection
from genomi.active_genome_index.source_intake.extension import approved_base
from genomi.operations import call_operation
from genomi.runtime import context
from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin
from tests.test_agi_portable import _export, _parse, _restore, isolated as isolated
from tests.test_multi_alignment import alignments
from tests.test_multi_intake import group, vcf

_CALLERS = all(shutil.which(tool) for tool in ("samtools", "bcftools"))


def _round_trip(tmp_path, monkeypatch, source, originals, **options):
    run = _parse(source, **options)
    expected = sorted({source_content_sha256(path) for path in originals})
    assert Path(run["agi_path"]).is_file()
    assert not Path(run["agi_build_path"]).exists()
    assert _parse(source, **options)["agi_snapshot_id"] == run["agi_snapshot_id"]
    for path in originals:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    saved = _export(run)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "replacement"))
    restored = _restore(saved)
    selected = context.active_accessible_agi_record()
    assert restored["agi_snapshot_id"] == selected["agi_snapshot_id"]
    assert selected["agi_member_digests"] == expected

    # Exercise the same downstream capabilities after a second, encrypted hop.
    receiving_home = str(tmp_path / "muse")
    with monkeypatch.context() as receiver:
        receiver.setenv("GENOMI_HOME", receiving_home)
        recipient = call_operation("active_genome_index.prepare_transfer", {})["recipient"]
    package = str(tmp_path / "index.agi.age")
    sent = call_operation("active_genome_index.export_transfer", {
        "agi_snapshot_id": selected["agi_snapshot_id"], "recipient": recipient,
        "destination": package, "confirmed_by_user": True,
    })
    monkeypatch.setenv("GENOMI_HOME", receiving_home)
    monkeypatch.setenv("GENOMI_SESSION_ID", "new-muse-session")
    received = call_operation("active_genome_index.restore_transfer", {
        "backup": package, "sha256": sent["sha256"], "user_nickname": "Muse owner", "confirmed_by_user": True,
    })
    selected = context.active_accessible_agi_record()
    assert received["agi_snapshot_id"] == sent["agi_snapshot_id"] == selected["agi_snapshot_id"]
    assert selected["agi_member_digests"] == expected
    # These fixtures supply direct calls, an array, alignments, or FASTQ
    # observations with no retained targets. None can corroborate a gap using
    # paired fragments plus corresponding genome counts at this allele.
    agi_reader = open_reader(selected["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE,
                             genome_build=options["genome_build"])
    assert agi_reader.retained_assessments([("1", 111, "A", "G")]) == {}
    return selected


@pytest.mark.parametrize("case,fmt,write", ActiveGenomeIndexContractFixtureMixin()._source_cases())
def test_callsets_arrays_and_genome_bundles(case, fmt, write, tmp_path, monkeypatch):
    source = write(tmp_path / case)
    run = _round_trip(tmp_path, monkeypatch, str(source), [source], genome_build="GRCh37")
    assert run["agi_source_format"] == fmt
    receipt = call_operation("active_genome_index.summarize", {})["preservation"]
    scope = "recorded_calls_and_intervals" if fmt in {"vcf", "gvcf", "genome"} else "assayed_array_sites"
    assert receipt["input_scope"] == [{"member": 0, "format": fmt, "scope": scope}]
    assert receipt["not_supplied"] == ["sequencing_reads"]
    assert receipt["backup"]["export_scope"] == "analysis_only"
    result = call_operation("active_genome_index.classify_genotype_support",
                            {"chrom": "1", "pos": 100, "ref": "A", "alt": "C"})
    assert result["agi_snapshot_id"] == run["agi_snapshot_id"]
    assert result["sample_observation"]["alt_allele_count"] == 2


@pytest.fixture(params=[True, False] if projection.engine else [False])
def projection_enabled(request, monkeypatch):
    if not request.param:
        monkeypatch.setattr(projection, "engine", None)
    return request.param


def _projection_receipt(enabled):
    summary = call_operation("active_genome_index.summarize", {})
    receipt = summary["preservation"]
    scopes = [r for r in receipt["input_scope"] if r["scope"] == "derived_observations"]
    expected = "observed" if enabled else "missing_projection_engine"
    assert scopes and all(row["genome_track"] == expected for row in scopes)
    reports = summary.get("combined_evidence", {}).get("genome_tracks") or receipt["retained_evidence"]["genome_tracks"]
    report, = reports
    assert report["state"] == expected
    operations = receipt["offline_operations"]
    assert {"query", "verify_integrity", "export_transfer"}.issubset(operations)
    assert ("query_retained_position_counts" in operations) == enabled
    assert (report["covered_positions"] > 0) == enabled
    assert call_operation("active_genome_index.verify_integrity", {
        "agi_snapshot_id": context.active_accessible_agi_record()["agi_snapshot_id"],
    })["integrity"] == "verified"
    return receipt


@pytest.mark.skipif(not _CALLERS, reason="native alignment tools")
@pytest.mark.parametrize("format_name", ["bam", "cram", "multi"])
def test_alignments_and_independent_fragment_depth(format_name, tmp_path, monkeypatch, projection_enabled):
    reference, bam, cram = alignments(tmp_path)
    if format_name == "multi":
        calls = vcf("calls.vcf", "1 201 . A G . PASS . GT:DP:GQ 0/1:30:60")
        source = group(calls, {"path": str(bam)}, {"path": str(cram)})
        paths = [Path(calls["path"]), bam, cram]
    else:
        paths = [bam if format_name == "bam" else cram]
        source = str(paths[0])
    run = _round_trip(tmp_path, monkeypatch, source, paths, reference_fasta=str(reference), genome_build="GRCh38")
    reference.unlink()
    assert run["agi_source_format"] == format_name
    receipt = _projection_receipt(projection_enabled)
    observed = {row["format"] for row in receipt["input_scope"] if row["scope"] == "derived_observations"}
    assert observed == ({"bam", "cram"} if format_name == "multi" else {format_name})
    assert "revisit_all_alignment_records" in receipt["requires_external_originals"]
    if "cram" in observed:
        assert "decode_cram_alignments" in receipt["requires_reference"]
    result = call_operation("active_genome_index.classify_genotype_support",
                            {"chrom": "1", "pos": 111, "ref": "A", "alt": "G"})
    assert result["sample_observation"]["alt_allele_count"] == 2
    if projection_enabled:
        for track in result["genome_tracks"]:
            point, = track["observations"]
            assert point["base_counts_forward_reverse"] == {"G": [24, 0]}
            assert point["q20_depth"] == 24
        shared, = result["genome_tracks"]
        if format_name == "multi":
            assert len(shared["shared_members"]) == 1
        observed_examples = call_operation("active_genome_index.inspect_reads", {
            "agi_snapshot_id":run["agi_snapshot_id"], "member":result["genome_tracks"][0]["member"],
            "region":"1:1-30", "limit":1,
        })
        assert observed_examples["scope"] == "exceptional_read_starts"
        assert observed_examples["examples"][0]["reason"] in {"low_mapping_quality","low_base_quality","supplementary"}
    else:
        assert not result.get("genome_tracks")
        assert "inspect_reads" not in receipt["offline_operations"]
    if format_name == "multi":
        observation = call_operation("active_genome_index.classify_region_callability", {"region": "1:101-115"})
        depth = observation["combined_evidence"]["alignment_depth"]
        assert [row["depth"] for row in depth] == [24, 24]
        assert len({row["member"] for row in depth}) == 2
        base = approved_base(run["agi_snapshot_id"])
        assert sorted(base.digests) == run["agi_member_digests"]
        assert base.reference_digest


@pytest.mark.skipif(not _CALLERS or not shutil.which("bwa-mem2"), reason="native FASTQ aligner")
def test_fastq_pair_retains_both_content_identities(tmp_path, monkeypatch):
    sequence = "".join(random.Random(1729).choices("ACGT", k=3000))
    reference = tmp_path / "reference.fa"
    reference.write_text(">1\n" + sequence + "\n")
    paths = []
    for i, read in enumerate((sequence[300:425], sequence[475:600][::-1].translate(str.maketrans("ACGT","TGCA"))), 1):
        path = tmp_path / f"lane_R{i}.fastq"
        path.write_text(f"@pair/{i}\n{read}\n+\n{'I' * 125}\n")
        paths.append(path)
    mate = source_content_sha256(paths[1])
    run = _round_trip(tmp_path, monkeypatch, str(paths[0]), paths,
                      reference_fasta=str(reference), genome_build="GRCh38")
    assert run["agi_mate_digest"] == mate
    assert run["agi_source_format"] == "fastq"
    assert sorted(approved_base(run["agi_snapshot_id"]).digests) == run["agi_member_digests"]


@pytest.mark.skipif(not _CALLERS or not shutil.which("minimap2"), reason="native alignment tools")
@pytest.mark.parametrize("grouped", [False, True])
def test_compact_fastq_alignment_survives_publication_and_restore(tmp_path, monkeypatch, grouped, projection_enabled):
    from genomi.active_genome_index import alignment

    monkeypatch.setattr(alignment, "_COMPACT_SORT_THRESHOLD", 1)
    seq = "".join(random.Random(1729).choices("ACGT", k=3000))
    reference = tmp_path / "reference.fa"
    reference.write_text(">1\n" + seq + "\n")
    alt = "A" if seq[350] != "A" else "G"
    first = seq[300:350] + alt + seq[351:425]
    second = seq[475:600][::-1].translate(str.maketrans("ACGT", "TGCA"))
    paths = []
    for mate, read in enumerate([first, second], 1):
        path = tmp_path / f"lane_R{mate}.fastq"
        path.write_text("".join(f"@read{i}/{mate}\n{read}\n+\n{'I' * len(read)}\n" for i in range(100)))
        paths.append(path)
    if grouped:
        calls = vcf("calls.vcf", "1 77 . A G . PASS . GT:DP:GQ 0/1:30:60")
        source = group(calls, {"path": str(paths[0]), "role": "reads_1", "pair": "lane"},
                       {"path": str(paths[1]), "role": "reads_2", "pair": "lane"})
        paths.append(Path(calls["path"]))
    else:
        source = str(paths[0])
    run = _round_trip(tmp_path, monkeypatch, source, paths, reference_fasta=str(reference), genome_build="GRCh38")
    assert run["agi_source_format"] == ("multi" if grouped else "fastq")
    receipt = _projection_receipt(projection_enabled)
    pair, = [r for r in receipt["input_scope"] if r["format"] == "fastq"]
    assert pair["cftr_repeat"] == "reference_unavailable"
    assert pair["screen_targets"] == 0
    assert "inspect_sequences_outside_retained_examples" in receipt["requires_external_originals"]
    result = call_operation("active_genome_index.classify_genotype_support",
                            {"chrom": "1", "pos": 351, "ref": seq[350], "alt": alt})
    assert result["sample_observation"]["alt_allele_count"] == 2
    panel = call_operation("active_genome_index.classify_genotype_support", {
        "alleles": [{"chrom": "1", "pos": 351, "ref": seq[350], "alt": alt}],
    })
    assert panel["agi_snapshot_id"] == result["agi_snapshot_id"]
    if projection_enabled:
        assert panel["results"][0]["genome_tracks"] == result["genome_tracks"]
        track, = result["genome_tracks"]
        point, = track["observations"]
        assert point["q20_depth"] == 100
    else:
        assert not panel["results"][0].get("genome_tracks")
        assert not result.get("genome_tracks")
    assert panel["results"][0]["sample_observation"] == result["sample_observation"]
    region = call_operation("active_genome_index.classify_region_callability", {"region": "1:345-355"})
    assert [d["depth"] for d in region["combined_evidence"]["alignment_depth"]] == [100]


@pytest.mark.skipif(not _CALLERS, reason="native alignment tools")
@pytest.mark.parametrize("grouped", [False, True])
def test_alignments_rebuild_on_force_and_projection_upgrade(tmp_path, monkeypatch, grouped):
    reference, bam, _ = alignments(tmp_path)
    source = str(bam)
    if grouped:
        source = group(vcf("calls.vcf", "1 201 . A G . PASS . GT:DP:GQ 0/1:30:60"), {"path": source})
    options = dict(reference_fasta=str(reference), genome_build="GRCh38")
    with monkeypatch.context() as degraded:
        degraded.setattr(projection, "engine", None)
        original = _parse(source, **options)
        _projection_receipt(False)
        forced = _parse(source, force=True, **options)
        assert forced["agi_snapshot_id"] != original["agi_snapshot_id"]
        assert _parse(source, **options)["agi_snapshot_id"] == forced["agi_snapshot_id"]
    current = _parse(source, **options)
    enabled = projection.engine is not None
    assert (current["agi_snapshot_id"] != forced["agi_snapshot_id"]) == enabled
    assert _parse(source, **options)["agi_snapshot_id"] == current["agi_snapshot_id"]
    _projection_receipt(enabled)
    assert Path(original["agi_path"]).is_file()
