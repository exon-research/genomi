"""Site counts describe observed FILTER text. FT affects individual call selection."""

import gzip

import duckdb
import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    active_genome_index_summary,
    append_reference_pass,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.genotype_qc import assess_sample_qc_from_agi
from genomi.active_genome_index.source_intake import parse_source
from genomi.operations import call_operation
from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin

HEADER = (
    "##fileformat=VCFv4.3\n##reference=GRCh38\n"
    "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS"
)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "filter-counts")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")


def _check(stats, passed, failed, unassessed, invalid=0):
    assert stats["pass_records"] == passed
    assert stats["fail_records"] == failed
    assert stats["unassessed_filter_records"] == unassessed
    assert stats["invalid_filter_records"] == invalid
    assert stats["total_records"] == passed + failed + unassessed + invalid


def test_streamed_site_counts_are_independent_of_ft_and_scan_limit(tmp_path):
    filters = [
        ("PASS", "LowGQ"), ("PASS", "PASS"), (".", "."), ("q10", "PASS"),
        ("q10;q20", "PASS"), ("pass", "PASS"), ("FAIL", "PASS"), ("", "PASS"),
    ]
    repeats = 520  # Cross the 4096-record batch boundary in a gzip stream.
    source = tmp_path / "calls.vcf.gz"
    rows = "".join(
        f"1\t{pos}\t.\tA\tC\t.\t{site}\t.\tGT:DP:GQ:FT\t0/1:30:50:{ft}\n"
        for pos, (site, ft) in enumerate(filters * repeats, 1)
    )
    source.write_bytes(gzip.compress(f"{HEADER}\n{rows}".encode()))
    parsed = call_operation("genomi.parse_source", {
        "source": str(source), "auto_reference_fasta": False, "parallel_workers": 2,
    })
    source.unlink()
    stats = call_operation("active_genome_index.summarize")["active_genome_index"]["stats"]
    assert parsed["steps"][0]["result"]["stats"] == stats
    summary = call_operation("active_genome_index.classify_callset_qc", {"scan_records": 1})["summary"]
    assert summary["filter_scope"] == "site_filter_per_indexed_record"
    for result in (stats, summary):
        _check(result, 2 * repeats, 4 * repeats, repeats, repeats)
    assert summary["filter_counts"]["q10;q20"] == repeats
    reader = open_reader(parsed["outputs"]["agi_path"], need=ActiveGenomeIndexNeed.VARIANT)
    assert [row["pos"] for row in reader.query_region("1", 1, 8, pass_only=True)] == [2, 3]


def test_deferred_parallel_build_counts_every_sample_once_including_skipped_blocks(tmp_path):
    source = tmp_path / "samples.g.vcf"
    cases = [
        ("C", "PASS", "0/1:LowGQ\t0/1:PASS"),
        ("<NON_REF>", "q10;q20", "0/0:PASS\t./.:PASS"),
        ("<NON_REF>", ".", "0/0:.\t0/0:PASS"),
        ("C", "LowQual", "1/1:PASS\t0/0:PASS"),
    ]
    source.write_text(HEADER + "\tT\n" + "".join(
        f"1\t{pos}\t.\tA\t{alt}\t.\t{site}\t.\tGT:FT\t{calls}\n"
        for pos, (alt, site, calls) in enumerate(cases * 1000, 1)
    ))
    serial = create_active_genome_index(source, tmp_path / "serial.sqlite", parallel_workers=1)
    path = tmp_path / "shards.sqlite"
    first = create_active_genome_index(source, path, parallel_workers=2, defer_reference=True)
    assert first["parallel_workers"] == 2 and first["status"] == "variants_ready"
    _check(first["stats"], 2000, 4000, 2000)
    assert first["stats"] == serial["stats"]
    append_reference_pass(path, parallel_workers=2)
    assert active_genome_index_summary(path)["stats"] == serial["stats"]


def test_qc_counts_indexed_runs_while_intake_counts_individual_blocks(tmp_path):
    source, path = tmp_path / "blocks.g.vcf", tmp_path / "index.sqlite"
    source.write_text(HEADER + "\n" + "".join(
        f"1\t{i}\t.\tA\t<NON_REF>\t.\t{site}\tEND={i}\tGT\t0/0\n"
        for i, site in enumerate(("PASS", "PASS", ".", ".", "q10", "q10"), 1)
    ))
    _check(create_active_genome_index(source, path)["stats"], 2, 2, 2)
    _check(assess_sample_qc_from_agi(path)["summary"], 1, 1, 1)


def test_combined_sources_count_each_retained_site_filter(tmp_path):
    members = []
    for i, site in enumerate(("PASS", "."), 1):
        source = tmp_path / f"{i}.vcf"
        source.write_text(
            f"{HEADER}\n1\t{i}\t.\tA\tC\t.\t{site}\t.\tGT:FT\t0/1:q10\n"
            f"1\t{i + 10}\t.\tA\tG\t.\tq10\t.\tGT:FT\t0/1:PASS\n"
        )
        members.append({"path": str(source)})
    parsed = parse_source({"members": members, "confirm_same_sample": True})
    path = parsed["outputs"]["agi_path"]
    _check(active_genome_index_summary(path)["stats"], 1, 2, 1)
    _check(assess_sample_qc_from_agi(path)["summary"], 1, 2, 1)


def test_genome_bundle_no_call_has_unassessed_site_filter(tmp_path):
    bundle = ActiveGenomeIndexContractFixtureMixin()._write_genome_bundle_dir(tmp_path / "sample.genome")
    file = next(bundle.rglob("data_0.parquet"))
    with duckdb.connect() as db:
        db.execute("create table calls as select * from read_parquet(?, hive_partitioning=false)", [str(file)])
        db.execute("update calls set genotype = null where pos = (select min(pos) from calls)")
        db.execute("copy calls to ? (format parquet)", [str(file)])
    path = parse_source(bundle)["outputs"]["agi_path"]
    for result in (active_genome_index_summary(path)["stats"], assess_sample_qc_from_agi(path)["summary"]):
        assert result["no_call_records"] == 1
        _check(result, 3, 0, 1)
