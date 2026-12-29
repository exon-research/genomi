"""Exercise streamed imports with multiple batches, archive members and failures."""

from contextlib import closing
import gzip
import json
from pathlib import Path
import zipfile

import pytest

from genomi.active_genome_index import _agi_build
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.active_genome_index.source_intake import parse_source
from genomi.active_genome_index.source_intake.bundle_files import BundleFiles
from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "stream-test")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")


@pytest.mark.parametrize("wrapped", [False, True])
def test_sorted_vcf_retains_every_call_in_parallel(tmp_path, wrapped, monkeypatch):
    text = (
        "##fileformat=VCFv4.2\n##reference=GRCh38\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
        + "".join(f"chr1\t{i}\trs{i}\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:37:66\n"
                  for i in range(1, 9001))
    ).encode()
    if wrapped:
        source = tmp_path / "calls.zip"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("nested/calls.vcf.gz", gzip.compress(text))
    else:
        source = tmp_path / "calls.vcf"
        source.write_bytes(text)
    scratch = []
    insert = _agi_build._insert_record_batch

    def observe(db, batch):
        work = Path(db.execute("pragma database_list").fetchone()[2]).parent
        scratch.append(sum(p.stat().st_size for p in work.rglob("*") if p.is_file()
                           and (".vcf" in p.name or "shard" in p.name)))
        return insert(db, batch)

    monkeypatch.setattr(_agi_build, "_insert_record_batch", observe)
    result = parse_source(source, parallel_workers=2)
    assert max(scratch) == 0
    source.unlink()
    agi = open_reader(result["outputs"]["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE)
    assert agi.complete
    with agi.connect() as db:
        assert [tuple(row) for row in db.execute("select pos,sample from records order by offset")] == [
            (i, "0/1:37:66") for i in range(1, 9001)
        ]
    assert len(agi.query_anchors(["rs9000"])[0]) == 1


def test_bundle_stages_only_the_current_partition_and_cleans_up_on_abort(tmp_path):
    bundle = ActiveGenomeIndexContractFixtureMixin()._write_genome_bundle_dir(tmp_path / "calls.genome")
    source = tmp_path / "calls.genome.zip"
    sample = next(bundle.rglob("data_0.parquet"))
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["files"]["variants.parquet"]["rows"] *= 2
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    with zipfile.ZipFile(source, "w") as archive:
        for name in ("manifest.json", "schema.json"):
            archive.write(bundle / name, f"calls.genome/{name}")
        for chrom in (1, 2):
            archive.write(sample, f"calls.genome/variants.parquet/chrom=chr{chrom}/data_0.parquet")
        archive.writestr("calls.genome/extra.bin", b"unused")
    work = tmp_path / "scratch"
    work.mkdir()
    files = BundleFiles(source, "calls.genome")
    with pytest.raises(RuntimeError, match="abort"), closing(files.parquet(work)) as partitions:
        for _ in range(2):
            current = next(partitions)
            assert [p for p in work.rglob("*") if p.is_file()] == [current]
        raise RuntimeError("abort")
    assert list(work.iterdir()) == []
    result = parse_source(source)
    counts = result["steps"][0]["result"]["chromosome_counts"]
    assert len(counts) == 2
    assert len(set(counts.values())) == 1
    limit = next(iter(counts.values())) + 1
    partial = parse_source(source, max_records=limit, force=True)
    assert partial["steps"][0]["result"]["stats"]["total_records"] == limit


def test_failed_stream_discards_only_its_own_partial_build(tmp_path, monkeypatch):
    source = tmp_path / "calls.vcf"
    source.write_text(ActiveGenomeIndexContractFixtureMixin()._contract_vcf_text())
    target = _agi_build.default_agi_path(source)
    original = source.read_bytes()
    with monkeypatch.context() as m:
        def interrupted(db, batch):
            assert target.is_file()
            raise RuntimeError("abort")

        m.setattr(_agi_build, "_insert_record_batch", interrupted)
        with pytest.raises(RuntimeError, match="abort"):
            parse_source(source)
    assert not target.exists()
    assert source.read_bytes() == original
    assert parse_source(source)["status"] == "completed"


def test_failed_reblocking_releases_private_files(tmp_path, monkeypatch):
    from genomi.active_genome_index import canonical

    source = tmp_path / "calls.vcf"
    source.write_text(ActiveGenomeIndexContractFixtureMixin()._contract_vcf_text())
    work = tmp_path / "work"

    def interrupted(*args, **kwargs):
        kwargs["stdout"].write(b"partial compressed bytes")
        raise RuntimeError("abort")

    monkeypatch.setattr(canonical.subprocess, "run", interrupted)
    with pytest.raises(RuntimeError, match="abort"):
        canonical.build_canonical_bgzip(source, work)
    assert list((work / "source").iterdir()) == []
    assert source.is_file()


def test_budget_rejection_keeps_selected_revision(tmp_path):
    from genomi.operations import call_operation
    from genomi.operations.registry.errors import OperationError

    first = tmp_path / "first.vcf"
    second = tmp_path / "second.vcf"
    for i, path in enumerate((first, second), 1):
        path.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh38\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            f"chr1\t{i}\trs{i}\tA\tG\t.\tPASS\t.\tGT\t0/1\n"
        )
    call_operation("genomi.parse_source", {"source": str(first)})
    before = call_operation("genomi.describe_context", {})["active_agi_snapshot_id"]
    with pytest.raises(OperationError) as err:
        call_operation("genomi.parse_source", {"source": str(second), "limit_workspace_to_input": True})
    assert err.value.code == "insufficient_import_space"
    assert err.value.details["input_bytes"] == second.stat().st_size
    assert call_operation("genomi.describe_context", {})["active_agi_snapshot_id"] == before
