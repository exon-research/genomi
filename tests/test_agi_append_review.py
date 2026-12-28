"""Offline extension and ownership checks on small synthetic deliveries."""

from pathlib import Path
import shutil

import pytest

from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.active_genome_index.source_intake import sequencing
from genomi.active_genome_index.source_intake.read_identity import same_reads, validate_fastq_pair
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context
from tests.test_multi_alignment import alignments
from tests.test_multi_intake import delivery, group, vcf


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "empty-home"))
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.setenv("GENOMI_SESSION_ID", "initial")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    monkeypatch.delenv("GENOMI_SHARED_EVIDENCE_DB", raising=False)


def _parse(source, nickname="first", **options):
    result = call_operation("genomi.parse_source", dict(source=source, user_nickname=nickname, **options))
    assert result["status"] == "completed"
    return context.active_accessible_agi_record()


def _reader(run):
    return open_reader(run["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE,
                       expected_snapshot_id=run["agi_snapshot_id"],
                       expected_artifact_sha256=run["agi_artifact_sha256"])


def _append(run, *members):
    return {**group(*members), "base_agi_snapshot_id": run["agi_snapshot_id"]}


@pytest.mark.parametrize("combined", [True, False])
def test_reimporting_a_single_member_cannot_grant_it_to_a_different_owner(combined):
    files = delivery()
    primary = files[0]["path"]
    selected = _parse(group(*files) if combined else primary)
    with pytest.raises(ValueError):
        _parse(primary, nickname="other")
    assert context.active_accessible_agi_record()["agi_snapshot_id"] == selected["agi_snapshot_id"]
    owners = list(context.load_registry()["users"].values())
    assert [(u["nickname"], u["agi_ids"]) for u in owners] == [("first", [selected["agi_id"]])]


def test_full_group_import_rebuilds_a_member_after_a_capped_preview():
    calls = vcf("first.vcf", "1 1 . A G . PASS . GT:DP:GQ 0/1:24:50",
                "1 4 . C G . PASS . GT:DP:GQ 0/1:23:55")
    other = vcf("second.vcf", "1 9 . C G . PASS . GT:DP:GQ 0/1:25:60")
    preview = _parse(calls["path"], max_records=1)
    assert _reader(preview).readiness["agi_record_limit"] == 1
    merged = _parse(group(calls, other))
    assert [r["pos"] for r in _reader(merged).query_region("1", 1, 10)] == [1, 4, 9]


@pytest.mark.parametrize("block_first", [True, False])
def test_reference_and_variant_conflict_is_symmetric_after_offline_append(block_first):
    variant = vcf("variant.vcf", "1 55 rs55 A G . PASS . GT:DP:GQ 0/1:29:57")
    reference = vcf("reference.vcf", "chr1 1 . A . . PASS END=100 GT:DP:GQ:MIN_DP 0/0:29:0:18")
    first, second = (reference, variant) if block_first else (variant, reference)
    original = _parse(first["path"])
    Path(first["path"]).unlink()
    merged = _parse(_append(original, second))
    assert _reader(merged).classify_site_calls([("1", 55)])[0]["state"] == "conflicting_calls"
    assert _reader(original).classify_site_calls([("1", 55)])[0]["state"] == "called"
    raw = _reader(original).query_region("1", 55, 55)[0]
    assert raw["genotype_quality"] == (0 if block_first else 57)


@pytest.mark.parametrize("label", ["block_A", "7"])
def test_identical_text_phase_sets_in_distinct_vcfs_do_not_link(label):
    primary = vcf("primary.vcf", f"1 100 . A C . PASS . GT:DP:GQ:PS 1|0:30:80:{label}")
    other = vcf("other.vcf", f"1 98 . TGA TGC . PASS . GT:DP:GQ:PS 0|1:30:80:{label}")
    for member in [primary, other]:
        path = Path(member["path"])
        header = '##FORMAT=<ID=PS,Number=1,Type=String,Description="Phase set">\n'
        path.write_text(path.read_text().replace("#CHROM", header + "#CHROM"))
    parent = _parse(primary["path"])
    merged = _reader(_parse(_append(parent, other)))
    records = merged.query_region("1", 98, 100)
    assert [r["pos"] for r in records] == [98, 100]
    assert records[0]["offset"] < 0 <= records[1]["offset"]
    assert [r["state"] for r in merged.classify_site_calls([("1", 98), ("1", 100)])] == ["called"] * 2
    for pos, ref, alt in [(98, "TGA", "TGC"), (100, "A", "C")]:
        assert merged.resolve_locus_genotype("1", pos, ref, alt)["support_status"] == "supported"


def test_new_session_needs_an_explicit_grant_before_offline_extension(monkeypatch):
    first, second, third = delivery()
    selected = _parse(group(first, second))
    for item in (first, second):
        Path(item["path"]).unlink()
    monkeypatch.setenv("GENOMI_SESSION_ID", "another")
    with pytest.raises(OperationError) as denied:
        _parse(_append(selected, third))
    assert denied.value.details["reason"] == "approved_active_snapshot_required"
    context.approve_agi_access(agi_id=selected["agi_id"])
    run = _parse(_append(selected, third))
    assert run["agi_parent_snapshot_id"] == selected["agi_snapshot_id"]
    sites = [("1", pos) for pos in (30, 45, 72, 81)]
    assert [r["state"] for r in _reader(run).classify_site_calls(sites)] == [
        "called", "overlapping_variant", "overlapping_variant", "called",
    ]


def _reads(label, *, quality="I"):
    return f"@pair {label}:N:0:synthetic\n{'ACGT' * 20}\n+\n{quality * 80}\n"


@pytest.mark.parametrize("reversed_labels", [False, True])
def test_single_fastq_rejects_unbalanced_or_reversed_mates_before_alignment(monkeypatch, reversed_labels):
    left = Path("lane_R1.fastq")
    right = Path("lane_R2.fastq")
    left.write_text(_reads(2 if reversed_labels else 1))
    right.write_text(_reads(1) if reversed_labels else _reads(2) * 2)
    reference = Path("reference.fa")
    reference.write_text(">1\n" + "ACGT" * 100 + "\n")
    monkeypatch.setattr(sequencing, "align_fastq_to_bam",
                        lambda *a, **k: pytest.fail("Invalid mates reached an aligner"))
    with pytest.raises(ValueError):
        _parse(str(left.resolve()), genome_build="GRCh38", reference_fasta=str(reference.resolve()))
    assert not context.load_registry()["agis"]


def test_quality_changes_prevent_false_duplicate_reads():
    left, right = Path("lane_R1.fastq"), Path("lane_R2.fastq")
    left.write_text(_reads(1))
    right.write_text(_reads(2))
    expected = validate_fastq_pair(left, right).signature()
    assert same_reads(expected, validate_fastq_pair(left, right).signature())
    right.write_text(_reads(2, quality="!"))
    assert not same_reads(expected, validate_fastq_pair(left, right).signature())


@pytest.mark.parametrize("reverse", [False, True])
def test_overlapping_reference_blocks_retain_both_flanks(reverse):
    left = vcf("left.vcf", "1 1 . A . . PASS END=50 GT:DP:GQ:MIN_DP 0/0:31:0:22")
    right = vcf("right.vcf", "1 40 . A . . PASS END=100 GT:DP:GQ:MIN_DP 0/0:29:0:18")
    first, second = (right, left) if reverse else (left, right)
    parent = _parse(first["path"])
    Path(first["path"]).unlink()
    merged = _parse(_append(parent, second))
    flanks = [("1", pos) for pos in (30, 51, 90)]
    assert [row["state"] for row in _reader(merged).classify_site_calls(flanks)] == ["called"] * 3


@pytest.mark.skipif(not (shutil.which("samtools") and shutil.which("bcftools")), reason="local variant caller")
def test_blocked_reimport_never_publishes_an_earlier_users_alignment(tmp_path, monkeypatch):
    reference, bam, _ = alignments(tmp_path)
    original = _parse(str(bam), genome_build="GRCh38", reference_fasta=str(reference))
    monkeypatch.setenv("GENOMI_SESSION_ID", "unapproved")
    monkeypatch.setattr(sequencing, "installed_reference_fasta", lambda build: {"status": "requires_library_install"})
    blocked = call_operation("genomi.parse_source", dict(source=str(bam), user_nickname="other", genome_build="GRCh38"))
    assert blocked["status"] == "requires_library_install"
    assert context.active_accessible_agi_record() is None
    registry = context.load_registry()
    assert registry["agis"][original["agi_id"]]["status"] == "parsed"
    assert [u["nickname"] for u in registry["users"].values()] == ["first"]


@pytest.mark.parametrize("symbol", ["!", "~", " ", "\x7f"])
def test_read_quality_boundaries(symbol):
    left, right = Path("lane_R1.fastq"), Path("lane_R2.fastq")
    left.write_text(_reads(1))
    right.write_text(_reads(2, quality=symbol))
    if symbol in ("!", "~"):
        assert validate_fastq_pair(left, right).count == 2
    else:
        with pytest.raises(ValueError):
            validate_fastq_pair(left, right)


@pytest.mark.parametrize("reverse", [False, True])
def test_provider_policy_stays_with_each_reference_block_after_append(reverse):
    from genomi.active_genome_index.genotype_qc import assess_sample_qc_from_agi

    left = vcf("left.vcf", "1 1 . A . . PASS END=50 GT:DP:GQ:MIN_DP 0/0:31:0:22")
    right = vcf("right.vcf", "1 40 . A . . PASS END=100 GT:DP:GQ:MIN_DP 0/0:29:0:18")
    path = Path(right["path"])
    path.write_text(path.read_text().replace("Sequencing.com", "GATK"))
    first, second = (right, left) if reverse else (left, right)
    parent = _parse(first["path"])
    Path(first["path"]).unlink()
    merged = _parse(_append(parent, second))
    Path(second["path"]).unlink()
    reader = _reader(merged)
    sites = [("1", pos) for pos in (30, 45, 90)]
    assert [r["state"] for r in reader.classify_site_calls(sites)] == [
        "called", "low_quality_call", "low_quality_call",
    ]
    intervals = [("1", 5, 30), ("1", 45, 49), ("1", 70, 80)]
    assert [r["state"] for r in reader.classify_reference_intervals(intervals)] == [
        "called", "low_quality_call", "low_quality_call",
    ]
    variants = [
        dict(variant_index=i, chrom=chrom, pos=pos, reference_allele="A",
             effect_allele="A", other_allele="G", effect_weight=1)
        for i, (chrom, pos) in enumerate(sites)
    ]
    assert [r["status"] for r in reader.dosage_for_variants(variants)] == ["matched", "missing", "missing"]
    qc = assess_sample_qc_from_agi(reader.agi_path, evidence_db=Path("qc.sqlite"))
    assert qc["summary"]["block_minimum_records"] == 1
    assert qc["summary"]["low_genotype_quality_records"] == 1


def test_only_sequence_dictionary_identifies_an_alignment_build():
    from genomi.active_genome_index.alignment import infer_genome_build_from_bam_header as infer

    assert infer("@PG\tCL:samtools /tmp/ab38def/HG38.bam\n@RG\tID:b37\n@SQ\tSN:chr10\tLN:42") is None
    assert infer("@PG\tCL:b37\n@SQ\tSN:chr1\tLN:248956422") == "GRCh38"
    assert infer("@SQ\tSN:chr12\tLN:40\tAS:GRCh37.p13") == "GRCh37"
    with pytest.raises(ValueError, match="conflicting_alignment_genome_builds"):
        infer("@SQ\tSN:1\tLN:249250621\tAS:GRCh38")
