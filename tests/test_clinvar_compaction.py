from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

from genomi.evidence import connect_evidence, query_clinvar, query_genotype_support
from genomi.evidence.store import clinvar_compaction
from genomi.evidence.store.clinvar_compaction import bind_installed_clinvar
from genomi.evidence.store.clinvar_records import clinvar_info_for_alleles, iter_clinvar_records_for_genes
from genomi.runtime import context as runtime_context
from genomi.runtime.libraries import manager
from genomi.runtime.sqlite_support import connect_readonly_sqlite, connect_sqlite
from tests.support.capabilities.clinvar_storage import ClinVarStorageCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


class ClinVarCompactionTests(McpTrajectoryMixin, ClinVarStorageCase):
    def test_match_and_scan_resume_reclaim_after_a_reader_releases_its_snapshot(self):
        source = self.install()
        sample = self.home / "sample.vcf"
        sample.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh38\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            "1\t100\trs100\tA\tG\t60\tPASS\t.\tGT\t0/1\n"
        )
        self.tool("genomi.parse_source", source=str(sample), genome_build="GRCh38")
        evidence = Path(runtime_context.active_agi_record()["evidence_db"])
        self.local_import(evidence, source)
        with connect_readonly_sqlite(evidence) as reader:
            reader.execute("begin")
            self.assertEqual(reader.execute("select count(*) from clinvar_variants").fetchone()[0], 261)
            match = self.tool("clinvar.match_variants")
            self.assertEqual(match["clinvar_compaction"]["status"], "pending")
            self.assertEqual(self.local_counts(evidence), (0, 0, 0))
            self.assertEqual(query_clinvar(evidence, "1", 100, "A", "T")["count"], 1)
        scan = self.tool("clinvar.scan_candidates")
        self.assertEqual(scan["clinvar_compaction"]["status"], "completed")
        self.assertGreater(scan["clinvar_compaction"]["reclaimed_bytes"], 0)
        self.assertTrue(scan["candidates_by_evidence_group"])

    def test_two_verified_copies_reclaim_pages_and_preserve_all_query_results(self) -> None:
        source = self.install(count=2100)
        self.local_import(self.first, source, gt="1/1")
        self.local_import(self.second, source)
        before = self.first.stat().st_size + self.second.stat().st_size
        info = clinvar_info_for_alleles(
            self.first, [("1", pos, "A", "G") for pos in range(100, 2200)], genome_build="GRCh38"
        )
        self.assertEqual(len(info), 2100)
        old = [query_clinvar(path, "1", 100, "A", "T") for path in (self.first, self.second)]
        self.assertEqual(self.local_counts(self.first), (2101, 4202, 4202))
        self.assertIsNone(manager.current_clinvar_index("GRCh38"))
        first = bind_installed_clinvar(self.first, "GRCh38")
        self.assertEqual(first["clinvar_compaction"]["status"], "completed")
        self.assertEqual(self.local_counts(self.second), (2101, 4202, 4202))
        second = bind_installed_clinvar(self.second, "GRCh38")
        self.assertEqual(second["metadata"]["clinvar_counts"], first["metadata"]["clinvar_counts"])
        after = self.first.stat().st_size + self.second.stat().st_size
        self.assertEqual(sum(r["clinvar_compaction"]["reclaimed_bytes"] for r in (first, second)), before - after)
        shared = self.attached(self.first)
        self.assertEqual(self.attached(self.second), shared)
        self.assertLess(shared.stat().st_size + after, before // 2)
        self.assertEqual(clinvar_info_for_alleles(self.first, info.keys(), genome_build="GRCh38"), info)
        for i, path in enumerate((self.first, self.second)):
            self.assertEqual(self.local_counts(path), (0, 0, 0))
            self.assertEqual(query_clinvar(path, "1", 100, "A", "T"), old[i])
            support = query_genotype_support(path, "1", 100, "A", "G")
            self.assertEqual(support["records"][0]["sample_observation"]["genotype"], ["1/1", "0/1"][i])
            with patch("genomi.evidence.store.clinvar_compaction._reclaim", side_effect=AssertionError):
                self.assertEqual(bind_installed_clinvar(path, "GRCh38")["status"], "cached")
        with connect_readonly_sqlite(shared) as db:
            tables = {row[0] for row in db.execute("select name from sqlite_master where type='table'")}
            self.assertEqual(tables, {"alleles", "descriptions", "gene_links", "rsid_links", "metadata", "info_blocks"})
        with connect_evidence(self.first) as db:
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                db.execute("delete from public_clinvar.alleles")

    def test_content_mismatch_even_at_equal_counts_prevents_switch(self) -> None:
        source = self.install()
        self.local_import(self.first, source)
        for statement, restore in (
            ("update clinvar_variants set raw_info_json='{}' where rowid=129",
             "update clinvar_variants set raw_info_json=? where rowid=129"),
            ("update clinvar_variant_genes set gene_symbol='BAD' where gene_symbol='ONE' and variant_rowid=8",
             "update clinvar_variant_genes set gene_symbol='ONE' where gene_symbol='BAD'"),
            ("update clinvar_variant_rsids set rsid='rs0' where rsid='rs101'",
             "update clinvar_variant_rsids set rsid='rs101' where rsid='rs0'"),
        ):
            with self.subTest(statement=statement):
                with connect_sqlite(self.first) as db:
                    original = db.execute("select raw_info_json from clinvar_variants where rowid=129").fetchone()[0]
                    db.execute(statement)
                with self.assertRaisesRegex(ValueError, "Different content"):
                    bind_installed_clinvar(self.first, "GRCh38")
                self.assertEqual(self.local_counts(self.first), (261, 522, 522))
                with connect_sqlite(self.first) as db:
                    db.execute(restore, (original,) if "?" in restore else ())

    def test_partial_and_custom_imports_are_retained(self) -> None:
        source = self.install()
        self.local_import(self.first, source, limit=1)
        custom = self.home / "custom.vcf.gz"
        custom.write_bytes(source.read_bytes())
        self.local_import(self.second, custom)
        for path, count in ((self.first, 2), (self.second, 261)):
            bind_installed_clinvar(path, "GRCh38")
            self.assertEqual(self.local_counts(path)[0], count)
            self.assertEqual(query_clinvar(path, "1", 100, "A", "T")["count"], 1)

    def test_concurrent_private_edit_defers_verification_without_losing_the_edit(self):
        self.local_import(self.first, self.install())
        reclaim = clinvar_compaction._reclaim

        def edit_then_reclaim(connection):
            with connect_sqlite(self.first) as writer:
                writer.execute("insert into metadata values ('private_edit', 'true')")
            return reclaim(connection)

        with patch.object(clinvar_compaction, "_reclaim", side_effect=edit_then_reclaim):
            result = bind_installed_clinvar(self.first, "GRCh38")
        self.assertEqual(result["clinvar_compaction"]["status"], "pending")
        self.assertEqual(query_clinvar(self.first, "1", 100, "A", "T")["count"], 1)
        retry = bind_installed_clinvar(self.first, "GRCh38")
        self.assertEqual(retry["clinvar_compaction"]["status"], "completed")
        with connect_readonly_sqlite(self.first) as db:
            self.assertEqual(db.execute("select value from metadata where key='private_edit'").fetchone()[0], "true")

    def test_transaction_failure_and_post_commit_retry(self) -> None:
        self.local_import(self.first, self.install(count=4096))
        before = query_clinvar(self.first, "1", 100, "A", "G")
        with patch("genomi.evidence.store.clinvar_compaction._upsert_metadata", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                bind_installed_clinvar(self.first, "GRCh38")
        self.assertEqual(self.local_counts(self.first), (4097, 8194, 8194))
        self.assertEqual(query_clinvar(self.first, "1", 100, "A", "G"), before)
        with patch("genomi.evidence.store.clinvar_compaction._reclaim", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                bind_installed_clinvar(self.first, "GRCh38")
        self.assertEqual(query_clinvar(self.first, "1", 100, "A", "G"), before)
        self.assertGreater(bind_installed_clinvar(self.first, "GRCh38")["clinvar_compaction"]["reclaimed_bytes"], 0)
        records = iter_clinvar_records_for_genes(
            self.first, ["ONE"], genome_build="GRCh38", pathogenic_labelled_only=True
        )
        self.assertEqual(len(list(records)), 4097)
