"""VCF coordinate provenance and final publication through a synthetic session."""

from pathlib import Path
from unittest.mock import patch

import pytest

from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
from genomi.active_genome_index.source_intake.vcf import vcf_build_confirmed
from genomi.active_genome_index.vcf import VcfHeader
from genomi.operations import OperationError, call_operation
from genomi.operations.registry.agi_access import open_agi
from genomi.runtime.static_dependencies import _infer_genome_build_from_header


@pytest.mark.parametrize(("meta", "expected"), [
    ("##contig=<ID=chr2>", None),
    ("##contig=<ID=chrM,length=16569>", None),
    ("##contig=<ID=chr1,length=2489564229>", None),
    ("##reference=sampleb37test.fa", None),
    ('##contig=<ID=chr2,description="an export, not a build",length=243199373>', "GRCh37"),
    ("##contig=<ID=2,length=242193529>", "GRCh38"),
    ("##contig=<ID=chr17,length=81195210>", "GRCh37"),
    ("##contig=<ID=chrX,length=156040895>", "GRCh38"),
    ("##contig=<ID=chrY,assembly=hg19>", "GRCh37"),
    ("##reference=GRCh38.p14.fa", "GRCh38"),
    ("##reference=file:///refs/hs37d5.fa", "GRCh37"),
    ("##referenceInfo=human_g1k_v37.fasta", "GRCh37"),
])
def test_build_requires_identifying_reference_or_sequence_dictionary(meta, expected):
    assert _infer_genome_build_from_header(VcfHeader([meta], [])) == expected


@pytest.mark.parametrize("first", ["##reference=hg38", "##contig=<ID=chr1,length=248956422>"])
def test_conflicting_assembly_evidence_is_rejected(first):
    with pytest.raises(ValueError, match="conflicting_genome_build"):
        _infer_genome_build_from_header(VcfHeader([first, "##contig=<ID=chr2,length=243199373>"], []))


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_CONTEXT", "")
    monkeypatch.setenv("GENOMI_SESSION_ID", "first-session")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    path = tmp_path / "calls.vcf"
    path.write_text(
        "##fileformat=VCFv4.3\n##contig=<ID=chr2>\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
        "chr2\t21\tvar\tC\tT\t.\tPASS\t.\tGT\t0/1\n"
    )
    return path


def parse(source, **params):
    return call_operation("genomi.parse_source", {
        "source": str(source), "auto_reference_fasta": False, "parallel_workers": 1, **params,
    })


def selected():
    return open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="reading test records", params={})


@pytest.mark.parametrize("build", ["GRCh37", "GRCh38"])
def test_assumption_and_confirmation_follow_each_revision_across_sessions(source, monkeypatch, build):
    first = parse(source)
    initial = selected()
    assert not vcf_build_confirmed(initial)
    assert first["warnings"][0]["assumed_genome_build"] == "GRCh38"
    repeated = parse(source)
    assert repeated["warnings"] == first["warnings"]
    assert repeated["outputs"] == first["outputs"]
    assert not vcf_build_confirmed(selected())

    explicit = parse(source, genome_build=build)
    confirmed = selected()
    assert vcf_build_confirmed(confirmed)
    assert confirmed.genome_build == build
    assert confirmed.verified_snapshot_id != initial.verified_snapshot_id
    assert not vcf_build_confirmed(initial)
    assert explicit["warnings"] == []

    monkeypatch.setenv("GENOMI_SESSION_ID", "second-session")
    with pytest.raises(OperationError):
        selected()
    # Supplying the exact file grants access in this fresh session.
    moved = source.rename(source.with_name("renamed.vcf"))
    cached = parse(moved)
    assert cached["steps"][0]["result"]["status"] == "cached"
    assert cached["warnings"] == []
    assert cached["genome_build"] == build
    assert selected().verified_snapshot_id == confirmed.verified_snapshot_id
    assert vcf_build_confirmed(selected())


def test_confirmation_does_not_follow_the_same_path_when_the_bytes_change(source):
    parse(source, genome_build="GRCh37")
    confirmed = selected()
    source.write_text(source.read_text().replace("0/1", "1/1"))
    replacement = parse(source)
    assert replacement["warnings"][0]["assumed_genome_build"] == "GRCh38"
    assert selected().verified_snapshot_id != confirmed.verified_snapshot_id
    assert not vcf_build_confirmed(selected())


def test_header_evidence_survives_removal_of_intake_file(source):
    source.write_text(source.read_text().replace("ID=chr2", "ID=chr2,length=243199373"))
    result = parse(source)
    assert result["genome_build"] == "GRCh37"
    assert result["warnings"] == []
    source.unlink()
    assert vcf_build_confirmed(selected())


@pytest.mark.parametrize("resume", [False, True])
def test_synchronous_gvcf_receipt_matches_the_final_registered_snapshot(source, resume):
    prefix, row = source.read_text().rsplit("chr2\t21", 1)
    source.write_text(prefix + "chr2\t1\t.\tA\t<NON_REF>\t.\tPASS\tEND=20\tGT\t0/0\nchr2\t21" + row)
    if resume:
        with patch("genomi.active_genome_index.source_intake.vcf.append_reference_pass", side_effect=OSError):
            pending = parse(source, genome_build="GRCh37")["steps"][0]["result"]
        assert pending["reference_pending"]
        assert pending["agi_snapshot_id"] == selected().verified_snapshot_id
    parsed = parse(source, genome_build="GRCh37")
    step = parsed["steps"][0]["result"]
    reader = selected()
    assert reader.complete and vcf_build_confirmed(reader)
    assert step["status"] == "completed"
    assert step["active_genome_index_complete"] and not step["reference_pending"]
    assert Path(step["agi_path"]) == reader.agi_path
    assert step["agi_snapshot_id"] == reader.verified_snapshot_id
    if resume:
        assert step["agi_snapshot_id"] != pending["agi_snapshot_id"]
    assert reader.query_region("2", 20, 20)[0]["record_kind"] == "reference_block"
    cached = parse(source)["steps"][0]["result"]
    assert cached["status"] == "cached"
    assert cached["agi_snapshot_id"] == step["agi_snapshot_id"]
