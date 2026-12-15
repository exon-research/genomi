from __future__ import annotations

import json
import sqlite3
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from genomi.evidence import connect_evidence, query_clinvar, query_genotype_support
from genomi.evidence.store.clinvar_compaction import compact_clinvar
from genomi.evidence.store.clinvar_records import clinvar_info_for_alleles, iter_clinvar_records_for_genes
from genomi.interfaces.cli import main
from genomi.runtime.libraries import manager
from genomi.runtime.sqlite_support import connect_readonly_sqlite, connect_sqlite
from tests.support.capabilities.clinvar_storage import ClinVarStorageCase


class ClinVarCompactionTests(ClinVarStorageCase):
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
        self.assertEqual(compact_clinvar(self.first)["status"], "requires_index")
        self.assertEqual(self.local_counts(self.first), (2101, 4202, 4202))
        self.assertIsNone(manager.current_clinvar_index("GRCh38"))
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["compact-clinvar", str(self.first), "--apply"]), 0)
        first = json.loads(out.getvalue())["databases"][0]
        self.assertTrue(first["retained_data_verified"])
        self.assertEqual(compact_clinvar(self.second)["status"], "verified")
        self.assertEqual(self.local_counts(self.second), (2101, 4202, 4202))
        second = compact_clinvar(self.second, apply=True)
        self.assertEqual(second["counts"], first["counts"])
        shared = self.attached(self.first)
        self.assertEqual(self.attached(self.second), shared)
        self.assertLess(shared.stat().st_size + first["after_bytes"] + second["after_bytes"], before // 2)
        self.assertEqual(clinvar_info_for_alleles(self.first, info.keys(), genome_build="GRCh38"), info)
        for i, path in enumerate((self.first, self.second)):
            self.assertEqual(self.local_counts(path), (0, 0, 0))
            self.assertEqual(query_clinvar(path, "1", 100, "A", "T"), old[i])
            support = query_genotype_support(path, "1", 100, "A", "G")
            self.assertEqual(support["records"][0]["sample_observation"]["genotype"], ["1/1", "0/1"][i])
            self.assertEqual(compact_clinvar(path, apply=True)["reclaimed_bytes"], 0)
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
                    compact_clinvar(self.first, apply=True)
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
            self.assertEqual(compact_clinvar(path, apply=True)["status"], "skipped")
            self.assertEqual(self.local_counts(path)[0], count)
            self.assertEqual(query_clinvar(path, "1", 100, "A", "T")["count"], 1)

    def test_transaction_failure_and_post_commit_retry(self) -> None:
        self.local_import(self.first, self.install(count=4096))
        before = query_clinvar(self.first, "1", 100, "A", "G")
        with patch("genomi.evidence.store.clinvar_compaction._upsert_metadata", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                compact_clinvar(self.first, apply=True)
        self.assertEqual(self.local_counts(self.first), (4097, 8194, 8194))
        self.assertEqual(query_clinvar(self.first, "1", 100, "A", "G"), before)
        with patch("genomi.evidence.store.clinvar_compaction._reclaim", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                compact_clinvar(self.first, apply=True)
        self.assertEqual(query_clinvar(self.first, "1", 100, "A", "G"), before)
        self.assertGreater(compact_clinvar(self.first, apply=True)["reclaimed_bytes"], 0)
        records = iter_clinvar_records_for_genes(
            self.first, ["ONE"], genome_build="GRCh38", pathogenic_labelled_only=True
        )
        self.assertEqual(len(list(records)), 4097)
