"""A ClinVar release is bound to the bytes that supplied its annotations."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

from genomi.evidence import (
    build_clinvar_gene_index,
    build_clinvar_rsid_index,
    import_clinvar_vcf,
    match_clinvar_variants,
)
from genomi.evidence.store import clinvar_import, clinvar_index
from genomi.evidence.store.clinvar_compaction import bind_installed_clinvar
from genomi.evidence.store.clinvar_index import IncompleteClinVarRelease
from genomi.evidence.store.clinvar_records import clinvar_info_for_alleles, imported_clinvar_release
from genomi.runtime import file_digests
from genomi.runtime.external import file_metadata
from genomi.runtime.libraries import manager, transforms
from genomi.runtime.sqlite_support import connect_sqlite
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

QUERY = "clinvar.query_matches"
HEADER = (
    "##fileformat=VCFv4.2\n##fileDate=20260312\n##reference=GRCh38\n"
    "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO"
)


def release(path: Path, rsid: int) -> str:
    """Replace a release, retaining the date, row count, size and mtime."""
    previous = path.stat() if path.exists() else None
    rows = "".join(f"2\t25\t{i}\tA\tG\t.\t.\tRS={rsid};CLNSIG=Benign\n" for i in range(101, 128))
    data = (HEADER + "\n" + rows).encode()
    if path.suffix == ".gz":
        data = gzip.compress(data, compresslevel=0, mtime=0)
    path.write_bytes(data)
    if previous:
        os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    return hashlib.sha256(data).hexdigest()


class ClinVarImportIdentityTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.managed = Path(manager.status("clinvar-grch38")["required_paths"][0])
        self.managed.parent.mkdir(parents=True, exist_ok=True)
        self.custom = self.genomi_home / "archive.vcf"
        self.db = self.genomi_home / "release.sqlite"
        self.sample = self.genomi_home / "sample.vcf"
        self.sample.write_text(HEADER + "\tFORMAT\tS\n2\t25\t.\tA\tG\t.\tPASS\t.\tGT\t0/1\n")

    def test_local_replacement_invalidates_import_matches_and_cursor(self):
        self.check_replacement(self.custom)

    def test_installed_replacement_invalidates_matches_and_cursor(self):
        self.check_replacement(self.managed)

    def test_managed_rewrite_within_one_filesystem_tick_then_stable_reuse(self):
        original = release(self.managed, 4001)
        stamp = file_digests.fingerprint(self.managed)
        with (
            file_digests.host_scope(),
            patch.object(file_digests, "fingerprint", return_value=stamp),
            patch("time.time_ns", return_value=stamp[-1] + 1_000_000) as clock,
        ):
            self.assertEqual(manager.installed_clinvar_digest("GRCh38"), original)
            replacement = release(self.managed, 8001)
            self.assertEqual(manager.installed_clinvar_digest("GRCh38"), replacement)
            clock.return_value = stamp[-1] + 5_000_000_000
            with patch.object(transforms, "sha256_file", wraps=transforms.sha256_file) as read:
                for _ in range(5):
                    self.assertEqual(manager.installed_clinvar_digest("GRCh38"), replacement)
                self.assertEqual(read.call_count, 1)

    def assert_release(self, digest, rsid):
        self.assertEqual(imported_clinvar_release(self.db)["source_sha256"], digest)
        allele = ("2", 25, "A", "G")
        rows = clinvar_info_for_alleles(self.db, [allele], genome_build="GRCh38")[allele]
        self.assertEqual({r["info"]["RS"] for r in rows}, {rsid})

    def check_replacement(self, source):
        self.tool("genomi.parse_source", source=str(self.sample), genome_build="GRCh38")
        old = release(source, 4001)
        original = file_metadata(source)
        if source == self.custom:
            self.assertEqual(import_clinvar_vcf(source, self.db)["status"], "completed")
            self.assertEqual(import_clinvar_vcf(source, self.db)["status"], "cached")
        first = self.tool(QUERY, db=str(self.db))
        params = first["evidence_envelope"]["next_actions"][0]["params"]
        self.assertEqual(self.tool(QUERY, db=str(self.db), **params)["page"]["remaining"], 0)
        output = self.genomi_home / "matches.jsonl"
        for status in ("completed", "cached"):
            self.assertEqual(match_clinvar_variants(self.sample, self.db, output)["status"], status)

        new = release(source, 8001)
        self.assertEqual(file_metadata(source), original)
        if source == self.custom:
            with self.assertRaisesRegex(RuntimeError, "force"):
                import_clinvar_vcf(source, self.db)
            self.assertEqual(imported_clinvar_release(self.db)["source_sha256"], old)
            import_clinvar_vcf(source, self.db, force=True)
        self.assertEqual(self.tool(QUERY, db=str(self.db), error=True, **params)["error"], "invalid_params")
        fresh = self.tool(QUERY, db=str(self.db))
        for result, digest, rsid in ((first, old, "4001"), (fresh, new, "8001")):
            self.assertEqual(result["clinvar_release"], {
                "genome_build": "GRCh38", "release": "20260312", "source_sha256": digest,
            })
            self.assertEqual({r["clinvar"]["info"]["RS"] for r in result["match_records"]}, {rsid})
        self.assertEqual(match_clinvar_variants(self.sample, self.db, output)["status"], "completed")
        hits = [json.loads(line)["clinvar"] for line in output.read_text().splitlines()]
        self.assertEqual({r["info"]["RS"] for r in hits}, {"8001"})

    def test_unverified_rows_require_a_fresh_import(self):
        release(self.custom, 4001)
        import_clinvar_vcf(self.custom, self.db)
        with connect_sqlite(self.db) as db:
            db.execute("delete from metadata where key = 'clinvar_source_sha256'")
        expected = release(self.custom, 8001)
        with self.assertRaisesRegex(RuntimeError, "force"):
            import_clinvar_vcf(self.custom, self.db)
        import_clinvar_vcf(self.custom, self.db, force=True)
        self.assert_release(expected, "8001")

    def test_local_change_during_cache_check_or_rebuild_preserves_committed_release(self):
        original = release(self.custom, 4001)
        import_clinvar_vcf(self.custom, self.db)
        for force in (False, True):
            with self.subTest(force=force):
                release(self.custom, 6001 if force else 4001)
                step = "_insert_clinvar_batch" if force else "_clinvar_import_cache"
                complete = getattr(clinvar_import, step)

                def replace(*args, **kwargs):
                    result = complete(*args, **kwargs)
                    release(self.custom, 8001)
                    return result

                with patch.object(clinvar_import, step, replace), self.assertRaises(IncompleteClinVarRelease):
                    import_clinvar_vcf(self.custom, self.db, force=force)
                self.assert_release(original, "4001")
        import_clinvar_vcf(self.custom, self.db, force=True)
        expected = hashlib.sha256(self.custom.read_bytes()).hexdigest()
        self.assert_release(expected, "8001")

    def test_installed_change_during_indexing_preserves_committed_release(self):
        original = release(self.managed, 4001)
        bind_installed_clinvar(self.db, "GRCh38")
        release(self.managed, 8001)
        build = clinvar_index.build_index

        def replace(*args):
            build(*args)
            release(self.managed, 9001)

        with patch.object(clinvar_index, "build_index", replace), self.assertRaises(IncompleteClinVarRelease):
            bind_installed_clinvar(self.db, "GRCh38")
        self.assert_release(original, "4001")
        bind_installed_clinvar(self.db, "GRCh38")
        expected = hashlib.sha256(self.managed.read_bytes()).hexdigest()
        self.assert_release(expected, "9001")

    def test_installed_replacement_preserves_distinct_local_rows_for_reuse(self):
        original = release(self.managed, 4001)
        import_clinvar_vcf(self.managed, self.db)
        build_clinvar_gene_index(self.db)
        build_clinvar_rsid_index(self.db)
        replacement = release(self.managed, 8001)
        bind_installed_clinvar(self.db, "GRCh38")
        self.assert_release(replacement, "8001")
        release(self.managed, 4001)
        self.assertEqual(import_clinvar_vcf(self.managed, self.db)["status"], "cached")
        self.assert_release(original, "4001")

    def test_partial_rows_and_sample_columns_preserve_previous_local_release(self):
        original = release(self.custom, 4001)
        import_clinvar_vcf(self.custom, self.db)
        site = "2\t25\t101\tA\tG\t.\t.\tRS=8001"
        private = "\tFORMAT\tPERSON\n" + site + "\tGT\t0/1\n"
        for body in (private, "\n" + site + "\tGT\t0/1\n", "\n" + site + "\n2\t26\n", "\n"):
            with self.subTest(body=body):
                self.custom.write_text(HEADER + body)
                with self.assertRaises(IncompleteClinVarRelease):
                    import_clinvar_vcf(self.custom, self.db, force=True)
                self.assert_release(original, "4001")
