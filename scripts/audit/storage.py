"""Rebuild and replay the two public, single-sample VCF storage fixtures."""

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from scripts.audit.genome import measure, verify_public_input


def compare_lines(reader, path):
    """Check every stored sample, field and annotation against the BGZF stream."""
    import pysam

    from genomi.active_genome_index.agi_info import InfoReader

    digest = hashlib.sha256()
    checked = packed = 0
    with reader.connect() as db, pysam.BGZFile(str(path), "rb") as source:
        decode = InfoReader(db)
        lines = (line for line in source if not line.startswith(b"#"))
        rows = db.execute(
            """select chrom, pos, coalesce(rsid, '.'), ref, alt, coalesce(qual, '.'),
                      filter, info, format, sample from records order by rowid"""
        )
        for row, line in zip(rows, lines, strict=True):
            chrom, pos, rsid, ref, alt, qual, filt, info, fmt, sample = row
            fields = (chrom, str(pos), rsid, ref, alt, qual, filt, decode(info), fmt, sample)
            restored = "\t".join(fields).encode("utf-8")
            if restored != line:
                raise AssertionError(f"VCF data row {checked + 1} differs")
            digest.update(restored)
            digest.update(b"\n")
            checked += 1
            packed += isinstance(info, int)
        print(json.dumps(dict(data_rows=checked, packed=packed, data_sha256=digest.hexdigest())), flush=True)
        if not checked:
            raise AssertionError("Empty audit input")


def run(path, build):
    verify_public_input(path, build)

    from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
    from genomi.operations import call_operation
    from genomi.operations.registry.agi_access import open_agi
    from genomi.runtime import context

    def parse():
        return call_operation("genomi.parse_source", dict(source=str(path), genome_build=build))

    first = measure("register", parse, 1)
    run_record = context.active_agi_record()
    snapshot = Path(run_record["agi_path"])
    root = Path(os.environ["GENOMI_HOME"])
    reader = measure(
        "verify",
        lambda: open_agi(need=ActiveGenomeIndexNeed.VARIANT, action="checking public storage"),
        3,
    )
    assert reader.complete and reader.agi_path == snapshot
    with reader.connect() as db:
        objects = dict(db.execute("select name, sum(pgsize) from dbstat group by name"))
    print(json.dumps(dict(sqlite_bytes=snapshot.stat().st_size, objects=objects)), flush=True)
    measure("exact_data_lines", lambda: compare_lines(reader, path), 1)
    repeated = measure("same_source", parse, 1)
    assert repeated["steps"][0]["result"]["status"] == "cached"
    assert first["outputs"]["agi_path"] == repeated["outputs"]["agi_path"] == str(snapshot)
    assert context.active_agi_record()["agi_snapshot_id"] == run_record["agi_snapshot_id"]
    files = [p for p in root.rglob("*") if p.is_file()]
    assert [p for p in files if p.suffix == ".sqlite" and p.stat().st_size >= snapshot.stat().st_size] == [snapshot]
    print(json.dumps(dict(home_after_repeat=sum(p.stat().st_size for p in files), snapshot_reused=True)), flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as home:
        os.environ.update(
            GENOMI_HOME=home, GENOMI_CONTEXT="", GENOMI_SESSION_ID="public-storage-audit",
            GENOMI_MCP_BACKGROUND="0",
        )
        run(Path(sys.argv[1]).resolve(), sys.argv[2])
