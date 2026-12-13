"""VCF annotation fidelity across storage, queries and schema transitions."""

import json
import zlib

import pytest

from genomi.active_genome_index.active_genome_index import (
    SCHEMA_VERSION,
    ActiveGenomeIndexNeedsReparse,
    ActiveGenomeIndexSchemaTooNew,
    append_reference_pass,
    connect_existing,
    create_active_genome_index,
    failure_summary,
    query_rsid,
)
from genomi.active_genome_index.agi_info import pack_agi_info, unpack_agi_info
from genomi.active_genome_index.export import export_variants


def test_info_roundtrip_boundaries():
    cache = {}
    for text in (".", "NOTE=" + "é" * 512, "A" * (1024 * 1024), "λ" * 600_000):
        assert unpack_agi_info(pack_agi_info(text, cache)) == text
    stream = zlib.compress(b"A" * 500)
    for malformed in (stream[:-1], stream + b"extra", zlib.compress(b"A" * 1_048_577)):
        with pytest.raises(ValueError, match="Invalid compressed"):
            unpack_agi_info(malformed)


def test_exact_agi_info_survives_intake_removal(tmp_path):
    source = tmp_path / "input.vcf"
    index = tmp_path / "agi.sqlite"
    export = tmp_path / "calls.vcf"
    info = "END=110;AF=0.0100,0.02;FLAG;GENE=HFE;NOTE=" + "abc123" * 200
    source.write_text(
        "##fileformat=VCFv4.2\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS1\tS2\n"
        f"1\t100\trs1\tA\tC,G\t.\tFAIL\t{info}\tGT\t1|2\t0/1\n"
        "1\t200\trs2\tA\tC\t.\tPASS\t.\tGT\t0/1\t0/0\n"
    )
    create_active_genome_index(source, index, parallel_workers=1)
    source.unlink()
    with connect_existing(index) as db:
        stored = db.execute("select info from records where pos=100").fetchone()[0]
        assert isinstance(stored, bytes) and len(stored) < len(info)
    records = query_rsid(index, "rs1")
    assert [record["info_raw"] for record in records] == [info, info]
    assert records[0]["info"]["FLAG"] is True
    assert records[0]["info"]["AF"] == "0.0100,0.02"
    assert records[0]["end"] == 110
    assert records[0]["info_genes"] == ["HFE"]
    summary = failure_summary(source, index)
    assert summary["variant_examples"][0]["info_raw"] == info
    json.dumps(summary)
    export_variants(index, export, pass_only=False)
    lines = [line.split("\t") for line in export.read_text().splitlines() if not line.startswith("#")]
    assert [line[7] for line in lines] == [info, "."]
    assert lines[0][9:] == ["1|2", "0/1"]


def test_schema_mismatch_blocks_export_append_and_downgrade(tmp_path):
    source = tmp_path / "input.vcf"
    index = tmp_path / "agi.sqlite"
    source.write_text(
        "##fileformat=VCFv4.2\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS1\n"
        "1\t100\trs1\tA\tG\t.\tPASS\t.\tGT\t0/1\n"
    )
    create_active_genome_index(source, index)
    for delta, error in ((-1, ActiveGenomeIndexNeedsReparse), (1, ActiveGenomeIndexSchemaTooNew)):
        with connect_existing(index) as db:
            db.execute("update metadata set value=? where key='schema_version'", (json.dumps(SCHEMA_VERSION + delta),))
        with pytest.raises(error):
            export_variants(index, tmp_path / "invalid.vcf")
        with pytest.raises(error):
            append_reference_pass(index, vcf_path=source)
    for reuse in (True, False):
        with pytest.raises(ActiveGenomeIndexSchemaTooNew):
            create_active_genome_index(source, index, reuse_existing=reuse)
