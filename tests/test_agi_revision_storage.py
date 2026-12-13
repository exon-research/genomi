"""Single-file AGI publication and exact-content checks on repeated registration."""

import os
from pathlib import Path
from unittest import mock

import pytest

from genomi.active_genome_index import revisions
from genomi.active_genome_index.active_genome_index import connect_existing, create_active_genome_index
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.runtime import context as runtime_context
from genomi.operations.registry.errors import OperationError


@pytest.fixture
def agi_build(tmp_path):
    source = tmp_path / "sample.vcf"
    source.write_text(
        "##fileformat=VCFv4.2\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSample\n"
        "1\t100\trs1\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:31:99\n"
    )
    build = tmp_path / "sample.sqlite"
    create_active_genome_index(source, build, genome_build="GRCh38", parallel_workers=1)
    return build


def test_published_revision_contains_live_wal_rows_without_sidecars(agi_build):
    with connect_existing(agi_build) as writer:
        assert writer.execute("pragma journal_mode = wal").fetchone()[0] == "wal"
        writer.execute("pragma wal_autocheckpoint = 0")
        writer.execute("update records set depth = 37, sample = '0/1:37:99'")
        writer.commit()
        assert Path(f"{agi_build}-wal").stat().st_size > 0
        revision = revisions.materialize_immutable_agi_revision(agi_build)
        path = Path(revision["agi_revision_path"])
        assert writer.execute("pragma journal_mode").fetchone()[0] == "wal"
        writer.execute("update records set depth = 39, sample = '0/1:39:99'")
        writer.commit()

    reader = open_reader(
        path,
        need=ActiveGenomeIndexNeed.VARIANT,
        expected_artifact_sha256=revision["agi_artifact_sha256"],
        expected_snapshot_id=revision["agi_snapshot_id"],
    )
    assert reader.query_rsid("rs1")[0]["depth"] == 37
    assert list(path.parent.iterdir()) == [path]


def test_repeat_registration_checks_one_artifact_and_rejects_changes(agi_build, tmp_path):
    run = runtime_context.infer_agi_record(
        tmp_path / "sample.vcf", agi_path=agi_build, genome_build="GRCh38", root=tmp_path
    )
    runtime_context.save_agi_to_registry(run, root=tmp_path)
    pin = runtime_context.load_registry(tmp_path)["agi_revisions"][run["agi_snapshot_id"]].copy()
    with mock.patch.object(
        revisions, "compute_agi_artifact_sha256", wraps=revisions.compute_agi_artifact_sha256
    ) as digest:
        runtime_context.save_agi_to_registry(run, root=tmp_path)
        assert digest.call_count == 1

    for override in (
        {"agi_id": "other"},
        {"agi_path": str(agi_build)},
        {"agi_artifact_sha256": "0" * 64},
    ):
        with pytest.raises(ValueError):
            runtime_context.save_agi_to_registry({**run, **override}, root=tmp_path)

    path = Path(run["agi_path"])
    os.chmod(path, 0o600)
    with path.open("ab") as artifact:
        artifact.write(b"changed")
    os.chmod(path, 0o400)
    with pytest.raises(revisions.ActiveGenomeIndexArtifactIntegrityError):
        runtime_context.save_agi_to_registry(run, root=tmp_path)
    assert runtime_context.load_registry(tmp_path)["agi_revisions"][run["agi_snapshot_id"]] == pin


@pytest.fixture
def managed_vcf(tmp_path, monkeypatch):
    from genomi.operations import call_operation

    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_CONTEXT", "")
    monkeypatch.setenv("GENOMI_SESSION_ID", "test-vcf-publication")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    source = tmp_path / "calls.vcf"
    source.write_text(
        "##fileformat=VCFv4.2\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
        + "".join(
            f"1\t{i}\trs{i}\tA\tG\t.\tPASS\tNOTE={'t' * 200}{i}\tGT:DP:GQ\t0/1:31:99\n"
            for i in range(1, 201)
        )
    )

    def parse(**options):
        return call_operation("genomi.parse_source", {"source": str(source), "genome_build": "GRCh38", **options})

    return parse


def test_registered_vcf_reuses_one_snapshot_and_retains_forced_history(managed_vcf):
    first = managed_vcf()
    run = runtime_context.active_agi_record()
    original = Path(run["agi_path"])
    build = Path(run["agi_build_path"])
    assert first["outputs"]["agi_path"] == run["outputs"]["agi_path"] == str(original)
    assert first["steps"][0]["result"]["agi_path"] == str(original)
    assert [p for p in build.parent.rglob("*.sqlite") if p.is_file()] == [original]
    for params in ({}, {"max_records": 4}):
        repeat = managed_vcf(**params)
        assert repeat["steps"][0]["result"]["status"] == "cached"
        assert repeat["outputs"] == first["outputs"]
        assert runtime_context.active_agi_record()["agi_build_path"] == str(build)
    limited = managed_vcf(force=True, max_records=3)
    assert limited["steps"][0]["result"]["stats"]["total_records"] == 3
    assert managed_vcf(max_records=3)["outputs"] == limited["outputs"]
    full = managed_vcf()
    assert full["steps"][0]["result"]["stats"]["total_records"] == 200
    changed = managed_vcf(genome_build="GRCh37")
    assert len({r["outputs"]["agi_path"] for r in (first, limited, full, changed)}) == 4
    assert sum(p.is_file() for p in build.parent.rglob("*.sqlite")) == 4
    old = open_reader(
        original,
        need=ActiveGenomeIndexNeed.VARIANT,
        expected_artifact_sha256=run["agi_artifact_sha256"],
        expected_snapshot_id=run["agi_snapshot_id"],
    )
    assert old.query_rsid("rs200")[0]["info"]["NOTE"] == "t" * 200 + "200"


def test_registration_failure_retains_reusable_work(managed_vcf):
    with mock.patch(
        "genomi.runtime.context.agi_selection.save_context_and_registry",
        side_effect=OSError("publication interrupted"),
    ):
        with pytest.raises(OSError, match="publication interrupted"):
            managed_vcf()
    recovered = managed_vcf()
    assert recovered["steps"][0]["result"]["status"] == "cached"
    assert recovered["steps"][0]["result"]["stats"]["total_records"] == 200


@pytest.mark.parametrize("damage", ["row", "header"])
def test_registered_vcf_checks_bytes_before_returning_a_cache_hit(managed_vcf, damage):
    first = managed_vcf()
    path = Path(first["outputs"]["agi_path"])
    path.chmod(0o600)
    if damage == "header":
        path.write_bytes(b"interrupted-copy")
    else:
        with connect_existing(path) as connection:
            connection.execute("update records set depth=1 where pos=5")
    with pytest.raises(OperationError, match="integrity") as error:
        managed_vcf()
    assert error.value.code == "active_genome_index_artifact_integrity_failed"
    recovered = managed_vcf(force=True)
    assert recovered["outputs"]["agi_path"] != str(path)
    assert path.exists()


@pytest.mark.parametrize("compressed", [False, True])
def test_assign_source_with_explicit_build_preserves_published_revision(managed_vcf, compressed, tmp_path):
    from genomi.operations import call_operation

    if compressed:
        import bz2

        source = tmp_path / "calls.vcf"
        archive = tmp_path / "renamed.data.bz2"
        archive.write_bytes(bz2.compress(source.read_bytes()))
        managed_vcf(source=str(archive))
    else:
        managed_vcf()
    run = runtime_context.active_agi_record()
    for extra in ({"genome_build": "GRCh38"}, {"genome_build": "auto"}, {"agi_path": run["agi_build_path"]}):
        call_operation("active_genome_index.assign_user_genome", {
            "nickname": "New profile", "source": run["agi_intake_source_path"], **extra
        })
        updated = runtime_context.active_agi_record()
        assert updated["agi_snapshot_id"] == run["agi_snapshot_id"]
        assert updated["agi_path"] == run["agi_path"]
        assert updated["genome_build"] == "GRCh38"
        assert runtime_context.require_registered_agi_revision(updated)["agi_artifact_sha256"] == run["agi_artifact_sha256"]


def test_reassigning_a_pinned_snapshot_cannot_change_its_assembly(managed_vcf):
    from genomi.operations import call_operation

    managed_vcf()
    before = runtime_context.active_agi_record()
    with pytest.raises(OperationError, match="genome build differs"):
        call_operation("active_genome_index.assign_user_genome", {
            "nickname": "Other profile",
            "source": before["agi_intake_source_path"],
            "genome_build": "GRCh37",
        })
    after = runtime_context.active_agi_record()
    assert (after["agi_snapshot_id"], after["genome_build"]) == (before["agi_snapshot_id"], "GRCh38")


def test_registered_newer_schema_blocks_force_even_if_work_is_gone(managed_vcf):
    from genomi.active_genome_index.active_genome_index import SCHEMA_VERSION

    first = managed_vcf()
    registry = runtime_context.load_registry()
    snapshot = first["active_genome_index"]["agi_snapshot_id"]
    registry["agi_revisions"][snapshot]["agi_schema_version"] = SCHEMA_VERSION + 1
    runtime_context.save_registry(registry)
    with pytest.raises(OperationError) as error:
        managed_vcf(force=True)
    assert error.value.code == "active_genome_index_schema_too_new"
    assert runtime_context.active_agi_record()["agi_snapshot_id"] == snapshot
