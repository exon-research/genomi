"""A .genome delivery must account for its rows and distinguish imputed calls."""

import gzip
import hashlib
import json
from pathlib import Path
import zipfile

import duckdb
import pytest

from genomi.active_genome_index.active_genome_index import (
    active_genome_index_readiness,
    active_genome_index_summary,
    connect_existing,
)
from genomi.active_genome_index.export import export_variants
from genomi.active_genome_index.primary_reference import PRIMARY, PrimaryReference
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
from genomi.active_genome_index.revisions import compute_agi_artifact_sha256
from genomi.active_genome_index.source_intake import parse_source
from genomi.operations import call_operation
from genomi.operations.registry.agi_access import open_agi
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context
from genomi.runtime.paths import genomi_data_root
from tests.test_agi_portable import _export, _parse, _restore, isolated as isolated
from tests.test_multi_intake import group, vcf
from tests.test_rare_variant_assessment import _target


def _manifest(bundle, rows):
    (bundle / "manifest.json").write_text(json.dumps({
        "schema_version": "1.0.0", "genome_build": "GRCh38",
        "files": {"variants.parquet": {"rows": rows}},
    }))


def _bundle(tmp_path, rows=6):
    bundle = tmp_path / "sample.genome"
    part = bundle / "variants.parquet" / "chrom=chr1"
    part.mkdir(parents=True)
    _manifest(bundle, rows)
    (bundle / "schema.json").write_text('{"version":"1.0.0"}')
    with duckdb.connect() as db:
        db.execute("""
            copy (
                select 'chr1:' || pos || ':A:G' as variant_id, pos, 'A' as ref, 'G' as alt,
                       'rs' || pos as rsid, struct_pack(symbol := NULL) as gene,
                       struct_pack(gt := [1,1], phased := false) as genotype,
                       struct_pack(origin := origin, call_confidence := confidence, imputation_r2 := r2,
                                   imputation_panel := panel, dp := depth, gq := gq) as quality
                from (values
                    (100, 'observed', 'high', NULL, NULL, 40, 50),
                    (200, 'imputed', 'low', 0.01, 'synthetic', 40, 50),
                    (300, 'imputed', 'low', 0.01, 'synthetic', NULL, NULL),
                    (400, 'imputed', 'high', 0.99, 'synthetic', 40, 50),
                    (500, 'observed', 'low', NULL, NULL, 40, 50),
                    (600, 'observed', 'high', 0.01, 'synthetic', 40, 50)
                ) t(pos,origin,confidence,r2,panel,depth,gq)
            ) to ? (format parquet)
        """, [str(part / "part.parquet")])
    return bundle


def _source(bundle, grouped):
    if not grouped:
        return str(bundle)
    return group(vcf("calls.vcf", "1 1 rs1 A G . PASS . GT:DP:GQ 1/1:40:50"), {"path": str(bundle)})


@pytest.mark.parametrize("rows", [5, 7, None, True, -1, 6.5, "6"])
def test_incorrect_or_unusable_manifest_cannot_register(tmp_path, rows):
    path = _bundle(tmp_path, rows)
    with pytest.raises(OperationError, match="genome_bundle_row_count"):
        _parse(str(path))
    assert not context.load_registry().get("agis")


def test_short_group_member_prevents_publication(tmp_path):
    with pytest.raises(OperationError) as error:
        _parse(_source(_bundle(tmp_path, 7), True))
    assert error.value.details["reason"] == "genome_bundle_row_count_mismatch"
    assert not context.load_registry().get("agis")


def test_capped_import_keeps_the_requested_limit_and_cannot_mask_a_short_delivery(tmp_path):
    bundle = _bundle(tmp_path, 7)
    sampled = _parse(str(bundle), max_records=2)
    readiness = active_genome_index_summary(sampled["agi_path"])
    assert readiness["stats"]["total_records"] == 2
    assert readiness["metadata"]["max_records"] == 2
    with pytest.raises(OperationError, match="genome_bundle_row_count_mismatch"):
        _parse(str(bundle))
    assert context.active_agi_record()["agi_snapshot_id"] == sampled["agi_snapshot_id"]


def test_unmanaged_work_cache_rechecks_bundle_contents(tmp_path):
    bundle = _bundle(tmp_path)
    parse_source(bundle)
    _manifest(bundle, 7)
    with pytest.raises(ValueError, match="genome_bundle_row_count_mismatch"):
        parse_source(bundle)


def _check_evidence():
    reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="check bundle observations")
    positions = range(100, 601, 100)
    doses = reader.dosage_for_variants([
        dict(variant_index=i, chrom="1", pos=pos, effect_allele="G", other_allele="A", effect_weight=1)
        for i, pos in enumerate(positions)
    ])
    for pos, dose in zip(positions, doses, strict=True):
        support = call_operation("active_genome_index.classify_genotype_support", {
            "chrom": "1", "pos": pos, "ref": "A", "alt": "G",
        })
        row, = support["matched_records"]
        info = row["info"]
        assert info["origin"] == ("imputed" if pos in (200, 300, 400) else "observed")
        assert info["call_confidence"] == ("high" if pos in (100, 400, 600) else "low")
        if pos in (200, 300, 400, 600):
            assert info["imputation_panel"] == "synthetic"
            assert float(info["imputation_r2"]) == (0.99 if pos == 400 else 0.01)
        if pos == 100:
            assert support["support_status"] == "supported"
            assert dose["effect_allele_dosage"] == 2
        else:
            assert support["sample_observation"]["observed"] is False
            assert support["sample_observation"]["alt_allele_count"] is None
            assert support["support_status"] == "no_call"
            assert support["accepted_report_evidence_classes"] == []
            assert row["sample"]["OGT"] == "1/1"
            assert (dose["status"], dose["reason"]) == ("missing", "no_call")
            assert dose["record"]["filter"] == row["filter"]


@pytest.mark.parametrize("grouped", [False, True])
def test_provenance_and_filters_survive_reuse_export_and_restore(tmp_path, monkeypatch, grouped):
    bundle = _bundle(tmp_path)
    source = _source(bundle, grouped)
    run = _parse(source)
    assert _parse(source)["agi_snapshot_id"] == run["agi_snapshot_id"]
    _check_evidence()
    exported = tmp_path / "passing.vcf"
    export_variants(run["agi_path"], exported, pass_only=True)
    assert {int(line.split("\t")[1]) for line in exported.read_text().splitlines() if not line.startswith("#")} == (
        {1, 100} if grouped else {100}
    )
    all_calls = tmp_path / "observations.vcf"
    export_variants(run["agi_path"], all_calls, pass_only=False, variants_only=False)
    lines = all_calls.read_text().splitlines()
    assert any(line.startswith("##FORMAT=<ID=OGT,") for line in lines)
    assert any(line.startswith("##INFO=<ID=imputation_r2,") for line in lines)
    imputed, = [line.split("\t") for line in lines if not line.startswith("#") and line.split("\t")[1] == "200"]
    assert imputed[6] == "UnverifiedGenomeCall"
    assert dict(zip(imputed[8].split(":"), imputed[9].split(":"), strict=True)) == {
        "GT": "./.", "DP": "40", "GQ": "50", "OGT": "1/1",
    }
    saved = _export(run)
    bundle.rename(tmp_path / "offline")
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "replacement"))
    _restore(saved)
    _check_evidence()


@pytest.mark.parametrize("grouped,missing_members", [(False, False), (True, False), (True, True)])
def test_original_reimport_replaces_an_unverified_pin_without_editing_it(tmp_path, grouped, missing_members):
    source = _source(_bundle(tmp_path), grouped)
    result = parse_source(source)
    work = Path(result["outputs"]["agi_path"])
    with connect_existing(work) as db:
        db.execute("delete from metadata where key='bundle_row_version'")
        if missing_members:
            db.execute("delete from metadata where key='members'")
    old = context.set_active_agi_from_source(
        result["source"], status="parsed", operation_result=result, grant_access=True, user_nickname="Original owner",
    )
    work.unlink()
    path = Path(old["agi_path"])
    assert active_genome_index_readiness(path)["status"] == "needs_reparse"
    with pytest.raises(OperationError) as caught:
        call_operation("active_genome_index.classify_genotype_support", {
            "chrom": "1", "pos": 100, "ref": "A", "alt": "G",
        })
    assert caught.value.code == "active_genome_index_needs_reparse"
    blocked = call_operation("active_genome_index.migrate", {"agi_snapshot_id": old["agi_snapshot_id"]})
    assert blocked["reason"] == "incomplete_bundle_call_evidence"
    run = _parse(source)
    assert run["agi_snapshot_id"] != old["agi_snapshot_id"]
    assert compute_agi_artifact_sha256(path) == old["agi_artifact_sha256"]
    _check_evidence()


@pytest.mark.parametrize("grouped", [False, True])
def test_only_direct_bundle_observations_reach_screening_and_triage(tmp_path, grouped):
    reference = genomi_data_root() / "resources" / "clinvar" / "GRCh38" / "clinvar.vcf.gz"
    reference.parent.mkdir(parents=True)
    with gzip.open(reference, "wt") as stream:
        stream.write("##fileformat=VCFv4.2\n##fileDate=2026-01-01\n##source=ClinVar\n")
        stream.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n")
        for pos in range(100, 601, 100):
            stream.write(_target(pos) + "\n")
    _parse(_source(_bundle(tmp_path), grouped))
    screen = call_operation("rare_variants.screen_secondary_findings", {})
    assert [row["variant"]["pos"] for row in screen["findings"]] == [100]
    coverage = screen["evidence_envelope"]["coverage"]
    assert (coverage["assessed_variant_count"], coverage["not_assessed_variant_count"]) == (1, 5)
    triage = call_operation("rare_variants.triage_candidates", {})
    assert [row["variant"]["pos"] for row in triage["candidates"]] == [100]


@pytest.mark.parametrize("grouped", [False, True])
def test_manifest_coordinates_cannot_be_relabelled_on_import_or_reuse(tmp_path, grouped):
    source = _source(_bundle(tmp_path), grouped)
    selected = _parse(source, genome_build="hg38")
    assert selected["genome_build"] == "GRCh38"
    for force in (False, True):
        with pytest.raises(OperationError) as caught:
            _parse(source, genome_build="GRCh37", force=force)
        assert (caught.value.details.get("reason") or str(caught.value)) == "genome_build_mismatch"
    assert context.active_agi_record()["agi_snapshot_id"] == selected["agi_snapshot_id"]


def _check_overlaps():
    reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="verify independent observations")
    active = context.active_accessible_agi_record()
    assert reader.verify_integrity(active["agi_member_digests"])["integrity"] == "verified"
    sites = [200, 300, 400]
    doses = reader.dosage_for_variants([
        dict(variant_index=i, chrom="1", pos=pos, effect_allele="G", other_allele="A", effect_weight=1)
        for i, pos in enumerate(sites)
    ])
    for pos, dose, count in zip(sites, doses, [2, None, 1], strict=True):
        support = call_operation("active_genome_index.classify_genotype_support", {
            "chrom": "1", "pos": pos, "ref": "A", "alt": "G",
        })
        if count is None:
            assert support["support_status"] == "no_call"
            assert (dose["status"], dose["reason"]) == ("missing", "no_call")
            continue
        assert support["support_status"] == "supported"
        assert support["sample_observation"]["alt_allele_count"] == count
        assert (dose["status"], dose["effect_allele_dosage"]) == ("matched", count)
        evidence = reader.multi_evidence("1", pos, pos)["supplemental_calls"]
        withheld, = [r for r in evidence if r["filter"] == "UnverifiedGenomeCall"]
        assert withheld["genotype"] == "./."
        assert "origin=imputed" in withheld["info"]


@pytest.mark.parametrize("base_kind", [None, "vcf", "bundle", "group"])
def test_withheld_imputation_does_not_mask_direct_evidence_on_append_or_restore(tmp_path, monkeypatch, base_kind):
    bundle = _bundle(tmp_path)
    calls = vcf("observed.vcf", "1 200 rs200 A G . PASS . GT:DP:GQ 1/1:40:50",
                "1 400 rs400 A G . PASS . GT:DP:GQ 0/1:40:50")
    member = {"path": str(bundle)}
    if base_kind is None:
        run = _parse(group(calls, member))
    else:
        source = {"vcf": calls["path"], "bundle": str(bundle), "group": _source(bundle, True)}[base_kind]
        base = _parse(source)
        run = _parse(dict(group(member if base_kind == "vcf" else calls), base_agi_snapshot_id=base["agi_snapshot_id"]))
        assert compute_agi_artifact_sha256(Path(base["agi_path"])) == base["agi_artifact_sha256"]
    _check_overlaps()
    saved = _export(run)
    bundle.rename(tmp_path / "offline")
    Path(calls["path"]).unlink()
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "replacement"))
    _restore(saved)
    _check_overlaps()


def test_real_conflicting_observation_still_prevents_direct_support(tmp_path):
    calls = vcf("observed.vcf", "1 100 rs100 A G . PASS . GT:DP:GQ 0/1:40:50")
    with pytest.raises(OperationError) as caught:
        _parse(group(calls, {"path": str(_bundle(tmp_path))}))
    assert caught.value.details["reason"] == "sample_fingerprint_mismatch"


@pytest.mark.parametrize("bundle_first", [False, True])
def test_withheld_imputation_inside_direct_reference_coverage(tmp_path, bundle_first, monkeypatch):
    bundle = _bundle(tmp_path)
    block = vcf("confident.g.vcf", "1 190 . A . . PASS END=210 GT:DP:GQ:MIN_DP 0/0:40:50:38")
    if bundle_first:
        base = _parse(str(bundle))
        _parse(dict(group(block), base_agi_snapshot_id=base["agi_snapshot_id"]))
    else:
        _parse(group(block, {"path": str(bundle)}))
    bases = b"A" * 240
    fasta = tmp_path / "test.fa"
    fasta.write_bytes(b">1\n" + bases + b"\n")
    monkeypatch.setitem(PRIMARY["GRCh38"], "1", (len(bases), hashlib.md5(bases, usedforsecurity=False).hexdigest()))
    reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="inspect reference")
    dose, = reader.dosage_for_variants([
        dict(variant_index=0, chrom="1", pos=200, effect_allele="G", other_allele="A", effect_weight=1)
    ], reference=PrimaryReference(fasta, "GRCh38"))
    assert dose["effect_allele_dosage"] == 0
    assert reader.verify_integrity(
        context.active_accessible_agi_record()["agi_member_digests"]
    )["integrity"] == "verified"


def test_archive_manifest_build_beyond_probe_limit_cannot_be_overridden_in_group(tmp_path):
    bundle = _bundle(tmp_path)
    manifest = bundle / "manifest.json"
    manifest.write_text(json.dumps({"notes": "x" * 270_000, **json.loads(manifest.read_text())}))
    archive = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as packed:
        for path in bundle.rglob("*"):
            if path.is_file():
                packed.write(path, arcname=path.relative_to(tmp_path))
    older = vcf("calls.vcf", "1 909 rs909 A G . PASS . GT:DP:GQ 1/1:40:50", build="GRCh37")
    with pytest.raises(OperationError) as mismatch:
        _parse(group(older, {"path": str(archive)}), genome_build="GRCh37")
    assert mismatch.value.details["reason"] == "genome_build_mismatch"
    assert not context.load_registry().get("agis")
    assert _parse(_source(archive, True))["genome_build"] == "GRCh38"

def test_a_bundle_still_needs_verified_rows_if_the_source_kind_is_missing(tmp_path):
    result = parse_source(_bundle(tmp_path))
    path = Path(result["outputs"]["agi_path"])
    with connect_existing(path) as db:
        db.execute("delete from metadata where key in ('source_kind', 'bundle_row_version')")
    assert active_genome_index_readiness(path)["status"] == "needs_reparse"
