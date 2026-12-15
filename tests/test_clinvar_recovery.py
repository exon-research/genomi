"""Exercise storage failures with disposable public releases and synthetic evidence stores."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from unittest.mock import patch

from genomi.capabilities.clinvar.static_annotation import init_static_run
from genomi.capabilities.clinvar.static_annotation.cache import _resolve_clinvar_cache_build
from genomi.capabilities.variant.variant_lookup import lookup_variant
from genomi.evidence import (
    connect_evidence,
    fetch_gene_evidence,
    init_evidence_db,
    query_clinvar,
    query_genotype_support,
    query_research_findings,
    record_research_findings,
)
from genomi.evidence.store.clinvar_compaction import bind_installed_clinvar, compact_clinvar
from genomi.evidence.store.clinvar_index import IncompleteClinVarRelease
from genomi.evidence.store.clinvar_match import match_clinvar_variants
from genomi.runtime.libraries import manager
from genomi.runtime.paths import shared_evidence_db_path
from genomi.runtime.sqlite_support import connect_sqlite
from tests.support.capabilities.clinvar_storage import ClinVarStorageCase
from tests.support.capabilities.external_layers import _insert_genotype_support


class ClinVarRecoveryTests(ClinVarStorageCase):
    def test_damaged_index_keeps_private_evidence_available_and_rebuilds(self):
        self.local_import(self.first, self.install())
        record_research_findings(self.first, {"findings": [{
            "scope": "private", "target": {"type": "gene", "gene": "ONE"},
            "source": {"title": "Fixture", "url": "https://example.test/one"},
            "finding": {"text": "Private test note."},
        }]})
        compact_clinvar(self.first, apply=True)
        original = query_clinvar(self.first, "1", 100, "A", "T")
        index = self.attached(self.first)
        for damage in (
            "delete from alleles where id = 2",
            "delete from info_blocks where id = 0",
            "update metadata set value = 'null' where key = 'clinvar_counts'",
        ):
            with self.subTest(damage=damage):
                with connect_sqlite(index) as db:
                    db.execute(damage)
                self.assertIsNone(manager.current_clinvar_index("GRCh38"))
                self.assertEqual(compact_clinvar(self.first)["status"], "requires_index")
                self.assertEqual(query_genotype_support(self.first, "1", 100, "A", "G")["count"], 1)
                self.assertEqual(query_research_findings(self.first, "gene", gene="ONE")["count"], 1)
                with self.assertRaises(FileNotFoundError):
                    query_clinvar(self.first, "1", 100, "A", "T")
                self.assertEqual(bind_installed_clinvar(self.first, "GRCh38")["status"], "completed")
                self.assertEqual(query_clinvar(self.first, "1", 100, "A", "T"), original)

        index.unlink()
        self.assertEqual(compact_clinvar(self.first, apply=True)["status"], "already_shared")
        self.assertEqual(query_clinvar(self.first, "1", 100, "A", "T"), original)

    def test_invalid_public_inputs_do_not_replace_a_readable_release(self):
        source = self.install()
        bind_installed_clinvar(self.first, "GRCh38")
        original = query_clinvar(self.first, "1", 100, "A", "T")
        ok = gzip.decompress(source.read_bytes())
        for broken in (
            gzip.compress(ok.replace(b"GRCh38", b"GRCh37.p13")),
            gzip.compress(ok.replace(b"\t100\t", b"\t0\t", 1)),
            gzip.compress(ok.replace(b"FILTER\tINFO", b"FILTER\tINFO\tFORMAT\tSAMPLE")),
            gzip.compress(ok)[:-5],
        ):
            with self.subTest(length=len(broken)):
                source.write_bytes(broken)
                with self.assertRaises(IncompleteClinVarRelease):
                    bind_installed_clinvar(self.first, "GRCh38")
                self.assertEqual(query_clinvar(self.first, "1", 100, "A", "T"), original)
                self.assertIsNone(manager.current_clinvar_index("GRCh38"))

    def test_linked_run_follows_parent_after_compaction(self):
        self.local_import(self.first, self.install())
        init_evidence_db(self.second)
        with connect_evidence(self.second, attach_shared=False) as db:
            db.execute("insert into metadata values('source_evidence_db', ?)", (json.dumps(str(self.first)),))
        before = query_clinvar(self.second, "1", 100, "A", "G")
        self.assertEqual(before["count"], 1)
        compact_clinvar(self.first, apply=True)
        self.assertEqual(query_clinvar(self.second, "1", 100, "A", "G"), before)
        self.assertEqual(query_genotype_support(self.second, "1", 100, "A", "G")["count"], 0)
        self.assertEqual(self.attached(self.first), self.attached(self.second))

    def test_public_queries_share_a_release_and_explicit_import_takes_priority(self):
        source = self.install(start=100)
        bind_installed_clinvar(self.first, "GRCh38")
        public = shared_evidence_db_path()
        init_evidence_db(public)
        self.assertEqual(fetch_gene_evidence("ONE", public)["clinvar_gene"]["total_records"], 261)
        self.assertEqual(query_clinvar(public, "1", 100, "A", "T")["count"], 1)
        custom = self.home / "other.vcf"
        custom.write_bytes(gzip.decompress(source.read_bytes()).replace(b"Pathogenic", b"Benign"))
        self.local_import(self.second, custom)
        result = lookup_variant(rsid="rs100", db=self.second, include_active_genome_index=False)
        self.assertEqual([r["clinical_significance"] for r in result["public_context"]["clinvar_by_rsid"]],
                         ["Benign", "Benign"])
        self.local_import(public, source)
        source.unlink()
        result = lookup_variant(rsid="rs100", db=self.second, include_active_genome_index=False)
        self.assertEqual([r["evidence_store"] for r in result["public_context"]["clinvar_by_rsid"]],
                         ["explicit_db", "explicit_db"])

    def test_refresh_between_manifest_and_match_preserves_last_output(self):
        self.install()
        bind_installed_clinvar(self.first, "GRCh38")
        output = self.home / "matches.jsonl"
        output.write_text("previous result")
        sample = self.home / "sample.vcf"
        sample.write_text("##fileformat=VCFv4.2\n")

        def switch_release(*args, **kwargs):
            self.install(start=900)
            bind_installed_clinvar(self.first, "GRCh38")
            return None

        with patch("genomi.evidence.store.clinvar_match.matching_manifest", side_effect=switch_release):
            with self.assertRaisesRegex(RuntimeError, "release changed"):
                match_clinvar_variants(sample, self.first, output)
        self.assertEqual(output.read_text(), "previous result")

    def test_explicit_reinitialization_refreshes_links_and_keeps_private_records(self):
        vcf = self.home / "sample.vcf"
        vcf.parent.mkdir(parents=True, exist_ok=True)
        vcf.write_text("##fileformat=VCFv4.2\n")
        db = Path(init_static_run(vcf)["evidence_db"])
        _insert_genotype_support(db, "1", 100, "A", "G")
        init_evidence_db(self.second)
        init_static_run(vcf, source_evidence_db=self.second, force=True)
        self.assertEqual(query_genotype_support(db, "1", 100, "A", "G")["count"], 1)

    def test_resolving_a_cache_never_reinitializes_unknown_private_tables(self):
        self.first.parent.mkdir(parents=True)
        with connect_sqlite(self.first) as db:
            db.execute("create table genotype_support(note text)")
            db.execute("insert into genotype_support values('keep this')")
        _, gap = _resolve_clinvar_cache_build(self.first, "GRCh38", operation="clinvar.match_variants", intent="test")
        self.assertEqual(gap["status"], "requires_library_install")
        self.install()
        with self.assertRaises(ValueError):
            bind_installed_clinvar(self.first, "GRCh38")
        with connect_sqlite(self.first) as db:
            self.assertEqual(db.execute("select note from genotype_support").fetchone()[0], "keep this")
