"""Array coordinate eligibility across immutable revisions, recovery and portable copies."""

import json
from pathlib import Path

import pytest

from genomi.active_genome_index.active_genome_index import (
    active_genome_index_readiness,
    active_genome_index_summary,
    connect_existing,
)
from genomi.active_genome_index.identity import source_content_sha256
from genomi.active_genome_index.revisions import compute_agi_artifact_sha256
from genomi.active_genome_index.source_intake import parse_source
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context
from genomi.runtime.paths import genomi_data_root
from tests.test_agi_array_builds import _EXPORTS
from tests.test_agi_portable import _export, _parse, _restore, isolated as isolated
from tests.test_multi_intake import group, vcf


def _source(tmp_path, case):
    path = tmp_path / "input.txt"
    path.write_text("# Genome build is 37\n" + _EXPORTS["23andme"])
    if case == "standalone":
        return str(path)
    if case == "primary":
        other = tmp_path / "second.txt"
        other.write_text(path.read_text().replace("100", "800"))
        member = {"path": str(other)}
    else:
        member = vcf("calls.vcf", "1 800 . A G . PASS . GT:DP:GQ 0/1:30:60", build="GRCh37")
    return group({"path": str(path)}, member)


def _copies():
    result = call_operation("active_genome_index.classify_genotype_support", {
        "chrom": "1", "pos": 100, "ref": "A", "alt": "G",
    })
    assert result["genome_build"] == "GRCh37"
    return result["sample_observation"]["alt_allele_count"]


@pytest.mark.parametrize("case", ["standalone", "primary", "supplemental", "without_members"])
def test_original_reimport_corrects_old_array_coordinates_without_editing_the_pin(tmp_path, case):
    source = _source(tmp_path, case)
    result = parse_source(source)
    work = Path(result["outputs"]["agi_path"])
    with connect_existing(work) as db:
        if case in {"standalone", "primary"}:
            db.execute("update metadata set value='2' where key='array_row_version'")
        else:
            db.execute("delete from metadata where key='array_row_version'")
        if case == "without_members":
            db.execute("delete from metadata where key='members'")
    old = context.set_active_agi_from_source(
        result["source"], status="parsed", operation_result=result, grant_access=True, user_nickname="Original owner",
    )
    work.unlink()
    path = Path(old["agi_path"])
    assert active_genome_index_readiness(path)["status"] == "needs_reparse"
    with pytest.raises(OperationError) as caught:
        _copies()
    assert caught.value.code == "active_genome_index_needs_reparse"
    blocked = call_operation("active_genome_index.migrate", {"agi_snapshot_id": old["agi_snapshot_id"]})
    assert blocked["reason"] == "unverified_array_genome_build"
    current = _parse(source)
    assert current["agi_snapshot_id"] != old["agi_snapshot_id"]
    assert _parse(source)["agi_snapshot_id"] == current["agi_snapshot_id"]
    assert _copies() == 1
    assert compute_agi_artifact_sha256(path) == old["agi_artifact_sha256"]


def test_supplemental_array_remains_eligible_when_extended_and_restored(tmp_path, monkeypatch):
    original = _parse(_source(tmp_path, "supplemental"))
    added = vcf("new.vcf", "1 900 . A G . PASS . GT:DP:GQ 0/1:30:60", build="GRCh37")
    child = _parse(dict(group(added), base_agi_snapshot_id=original["agi_snapshot_id"]))
    assert _copies() == 1
    saved = _export(child)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "replacement"))
    _restore(saved)
    assert _copies() == 1


def test_recovery_rebuilds_old_verified_array_partition_before_combining(tmp_path):
    source = _source(tmp_path, "supplemental")
    with pytest.raises(ValueError, match="sample_identity_confirmation_required"):
        parse_source(dict(source, confirm_same_sample=False))
    staged, = [
        path for path in genomi_data_root().glob("*/work/partitions/*/partition.sqlite")
        if active_genome_index_summary(path)["metadata"]["source_format"] == "23andme"
    ]
    with connect_existing(staged) as db:
        db.execute("update metadata set value='2' where key='array_row_version'")
        db.execute("update records set genotype='AA',sample='AA',observed_alleles='[\"A\",\"A\"]'")
    staged.with_name("verified.json").write_text(json.dumps({"digest": source_content_sha256(staged)}))
    _parse(source)
    assert _copies() == 1
