"""Single-file AGI publication and exact-content checks on repeated registration."""

import os
from pathlib import Path
from unittest import mock

import pytest

from genomi.active_genome_index import revisions
from genomi.active_genome_index.active_genome_index import connect_existing, create_active_genome_index
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.runtime import context as runtime_context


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
