"""A source larger than the temporary database still supports exact reader joins."""

import sqlite3

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)
from genomi.runtime.sqlite_support import connect_sqlite


def test_match_scan_under_small_temp_limit_preserves_evidence_transaction(tmp_path):
    vcf = tmp_path / "source.vcf"
    with vcf.open("w") as stream:
        stream.write(
            "##fileformat=VCFv4.2\n##contig=<ID=chr1,length=9000>\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            '##FORMAT=<ID=FT,Number=1,Type=String,Description="Call filter">\n'
            '##INFO=<ID=S,Number=1,Type=String,Description="Source">\n'
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
        )
        for pos in range(1, 8193):
            gt = ("2/2:PASS", "1/2:.", "1/1:LowGQ", "0/1:PASS")[pos % 4]
            stream.write(
                f"chr1\t{pos}\t.\tA\tC,G\t50\tPASS\tS={pos:08d}\tGT:FT\t{gt}\n"
            )
    path = tmp_path / "genome #1.sqlite"
    create_active_genome_index(vcf, path, reuse_existing=False)
    reader = open_reader(
        path, need=ActiveGenomeIndexNeed.VARIANT, genome_build="GRCh38"
    )
    with connect_sqlite(":memory:") as db:
        db.execute("pragma temp_store=file")
        assert db.execute("pragma temp.max_page_count=32").fetchone()[0] == 32
        db.execute("create table release(version text)")
        db.execute("insert into release values ('pending')")
        reader.stage_clinvar_match_records(db)
        assert reader.clinvar_match_counts(db, pass_only=True, max_records=3) == (
            2,
            1,
            3,
        )
        assert reader.clinvar_match_counts(db, pass_only=True, max_records=None) == (
            6144,
            2048,
            8192,
        )
        assert reader.clinvar_match_counts(db, pass_only=False, max_records=None) == (
            8192,
            0,
            10240,
        )
        sql = reader.clinvar_match_records_cte_sql(pass_only=True, max_records=None)
        assert tuple(
            db.execute(
                sql
                + """
            select pos, agi_info_text(info), genotype_filter, clinvar_match_alt
            from selected_records where pos = 8192
        """
            ).fetchone()
        ) == (8192, "S=00008192", "PASS", "G")
        # Input stays read-only. A pre-existing caller transaction remains in force.
        (name,) = [r[1] for r in db.execute("pragma database_list") if r[2]]
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute(f"create table {name}.write_probe(id integer)")
        db.rollback()
        assert db.execute("select count(*) from release").fetchone()[0] == 0
