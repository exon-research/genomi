"""VCF annotation fidelity across storage, queries and schema transitions."""

import json
import sqlite3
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
    query_region,
    query_rsid,
)
from genomi.active_genome_index.agi_info import InfoReader, pack_info
from genomi.active_genome_index.export import export_variants


@pytest.fixture
def blocks():
    db = sqlite3.connect(":memory:")
    db.execute("create table info_blocks(id integer primary key, payload blob not null)")
    try:
        yield db
    finally:
        db.close()


def test_info_roundtrip_boundaries(blocks):
    values = [".", "000123", "NOTE=" + "é" * 512, "A" * (1024 * 1024), "λ" * 600_000,
              "x" * 40 + "\0" + "y" * 40, "N" * 24] + ["T" * 24] * 1200
    packed = pack_info(blocks, values)
    decode = InfoReader(blocks)
    assert list(map(decode, reversed(packed))) == values[::-1]
    assert blocks.execute("select sum(length(payload)) from info_blocks").fetchone()[0] < 10000


def test_invalid_blocks_fail_closed(blocks):
    ref, = pack_info(blocks, ["NOTE=" + "abc" * 512])
    stream = zlib.compress(b"A" * 500)
    for malformed in (stream[:-1], stream + b"extra", stream[:-1] + b"x",
                      zlib.compress(b"A" * 1_048_577), zlib.compress(b"x\0" * 1024)):
        blocks.execute("update info_blocks set payload=?", (malformed,))
        with pytest.raises(ValueError, match="Invalid compressed"):
            InfoReader(blocks)(ref)
    blocks.execute("update info_blocks set payload=?", (stream,))
    with pytest.raises(ValueError, match="slot"):
        InfoReader(blocks)(ref + 1)
    blocks.execute("delete from info_blocks")
    with pytest.raises(ValueError, match="Missing"):
        InfoReader(blocks)(ref)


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
        size = db.execute("select sum(length(payload)) from info_blocks").fetchone()[0]
        assert 0 < size < len(info)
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


def test_gvcf_reference_runs_retain_annotations_and_export_actual_span(tmp_path):
    source = tmp_path / "input.g.vcf"
    index = tmp_path / "agi.sqlite"
    output = tmp_path / "export.vcf"
    note = "X" * 512
    source.write_text(
        "##fileformat=VCFv4.2\n"
        '##INFO=<ID=END,Number=1,Type=Integer,Description="End">\n'
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS1\n"
        "1\t100\t.\tA\t<NON_REF>\t.\tPASS\tEND=109\tGT\t0/0\n"
        "1\t110\t.\tC\t<NON_REF>\t.\tPASS\tEND=119\tGT\t0/0\n"
        f"1\t120\t.\tG\t<NON_REF>\t.\tPASS\tEND=129;NOTE={note}\tGT\t0/0\n"
        "1\t130\t.\tT\t<NON_REF>\t.\tPASS\tEND=139;NOTE=Y\tGT\t0/0\n"
        "1\t140\t.\tC\t<NON_REF>\t.\tPASS\tEND=149\tGT:LEN\t0/0:10\n"
        "1\t150\t.\tG\t<NON_REF>\t.\tPASS\tEND=159\tGT:LEN\t0/0:10\n"
    )
    create_active_genome_index(source, index, parallel_workers=1)
    rows = query_region(index, "1", 100, 159, variants_only=False)
    expected = ["END=119", f"END=129;NOTE={note}", "END=139;NOTE=Y", "END=149", "END=159"]
    assert [r["info_raw"] for r in rows] == expected
    assert [r["end"] for r in rows] == [119, 129, 139, 149, 159]
    export_variants(index, output, variants_only=False)
    assert [s.split("\t")[7] for s in output.read_text().splitlines() if not s.startswith("#")] == expected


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


@pytest.mark.parametrize("deferred", [False, True])
def test_info_block_references_survive_merging_and_reference_append(tmp_path, deferred):
    source = tmp_path / "mixed.vcf"
    index = tmp_path / "mixed.sqlite"
    export = tmp_path / "mixed-export.vcf"
    lines = []
    for pos in range(1, 1401):
        alt, gt = ("C,G", "1|2") if pos % 2 else ("<NON_REF>", "0/0")
        annotation = f"POS_TAG={pos};NOTE=" + "xy" * 100 if pos % 7 else "001234"
        lines.append(f"1\t{pos}\t.\tA\t{alt}\t.\tPASS\t{annotation}\tGT:DP:GQ\t{gt}:20:90")
    source.write_text(
        "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
        + "\n".join(lines) + "\n"
    )
    result = create_active_genome_index(
        source, index, defer_reference=deferred, parallel_workers=3, commit_every=59
    )
    assert result["parallel_workers"] > 1
    if deferred:
        append_reference_pass(index, parallel_workers=3)
    source.unlink()
    export_variants(index, export, variants_only=False)
    assert [s for s in export.read_text().splitlines() if not s.startswith("#")] == lines
