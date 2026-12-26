from __future__ import annotations

import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from genomi.active_genome_index.source_intake import parse_source
from genomi.capabilities.clinvar.static_annotation import build_static_annotation, match_static_clinvar
from genomi.capabilities.variant.variant_lookup import lookup_variant
from genomi.evidence import (
    connect_evidence,
    fetch_gene_evidence,
    import_clinvar_vcf,
    import_population_vcf,
    query_clinvar,
    query_population_frequency,
)
from genomi.evidence.store.clinvar_compaction import bind_installed_clinvar
from genomi.evidence.store.clinvar_records import (
    clinvar_info_for_alleles,
    imported_clinvar_release,
    iter_clinvar_records_for_genes,
)
from genomi.evidence.store.clinvar_release import stored_release
from genomi.runtime.libraries import manager
from genomi.runtime.liftover import chain_file_path, get_liftover
from tests.support.capabilities.clinvar_storage import ClinVarStorageCase
from tests.support.capabilities.external_layers import TINY_POPULATION


class SharedClinVarIndexTests(ClinVarStorageCase):
    def test_gene_projection_keeps_the_same_records_and_decodes_requested_info(self) -> None:
        source = self.install(count=2)
        self.local_import(self.first, source)
        bind_installed_clinvar(self.second, "GRCh38")
        for db in (self.first, self.second):
            with self.subTest(db=db):
                def records(**options):
                    return list(iter_clinvar_records_for_genes(
                        db, ["ONE", "TWO"], genome_build="GRCh38", pathogenic_labelled_only=True, **options
                    ))

                full = records()
                self.assertEqual({row["gene"] for row in full}, {"ONE", "TWO"})
                labels = [{k: v for k, v in row.items() if k != "info"} for row in full]
                self.assertEqual(records(info_genes=[]), labels)
                self.assertEqual(records(info_genes=["two"]), [
                    row if row["gene"] == "TWO" else label for row, label in zip(full, labels, strict=True)
                ])

    def sample(self, name, pos, build="GRCh38") -> Path:
        sample = self.home / f"{name}.vcf"
        sample.write_text(
            f"##fileformat=VCFv4.2\n##reference={build}\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            f"#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t{name}\n"
            f"1\t{pos}\trs{pos}\tA\tG\t60\tPASS\t.\tGT\t0/1\n",
            encoding="utf-8",
        )
        return sample

    def test_two_runs_share_one_index_and_keep_distinct_match_files(self) -> None:
        self.install()
        self.install("GRCh37", "2026-02-01", start=700)
        samples = [self.sample("A", 100), self.sample("B", 101), self.sample("C", 700, "GRCh37")]
        builds = ["GRCh38", "GRCh38", "GRCh37"]
        databases = [Path(parse_source(sample, genome_build=build)["evidence_db"]) for sample, build in zip(samples, builds)]

        def match(i: int):
            return match_static_clinvar(samples[i], evidence_db=databases[i], genome_build=builds[i])

        with ThreadPoolExecutor(max_workers=3) as workers:
            results = list(workers.map(match, range(3)))
        self.assertEqual(self.attached(databases[0]), self.attached(databases[1]))
        self.assertNotEqual(self.attached(databases[0]), self.attached(databases[2]))
        self.assertEqual(len({result["output"] for result in results}), 3)
        for i, result in enumerate(results):
            row = json.loads(Path(result["output"]).read_text(encoding="utf-8"))
            self.assertEqual(row["clinvar"]["pos"], [100, 101, 700][i])
            self.assertEqual(row["clinvar"]["genome_build"], builds[i])
            self.assertEqual(self.local_counts(databases[i]), (0, 0, 0))
            self.assertEqual(match(i)["status"], "cached")
        with patch("genomi.evidence.store.clinvar_index.build_index", side_effect=AssertionError("duplicate build")):
            parse_source(samples[0], genome_build="GRCh38")
            forced = match_static_clinvar(samples[0], evidence_db=databases[0], force=True, genome_build="GRCh38")
            self.assertEqual(forced["stats"]["written_records"], 1)

    def test_static_build_and_focused_match_share_rows_and_keep_frequency_link(self) -> None:
        self.install()
        shared = self.home / "other-public.sqlite"
        import_population_vcf(TINY_POPULATION, shared, source="test", genome_build="GRCh38")
        vcf = self.sample("A", 100)
        result = build_static_annotation(vcf, genome_build="GRCh38", shared_evidence_db=shared)
        db = Path(result["evidence_db"])
        self.assertEqual(result["shared_sync"]["inserted"]["clinvar_variants"], 0)
        self.assertEqual(self.local_counts(db), (0, 0, 0))
        self.assertEqual(self.local_counts(shared), (0, 0, 0))
        self.assertEqual(result["evidence_summary"]["tables"]["clinvar_variants"], 261)
        self.assertEqual(query_population_frequency(db, "1", 10250, "A", "C")["count"], 1)
        self.assertEqual(match_static_clinvar(vcf, evidence_db=db, genome_build="GRCh38")["stats"]["written_records"], 1)
        self.assertEqual(fetch_gene_evidence("ONE", db)["clinvar_gene"]["total_records"], 261)
        result = lookup_variant(rsid="rs100", db=db, genome_build="GRCh38", include_active_genome_index=False)
        self.assertEqual([row["alt"] for row in result["public_context"]["clinvar_by_rsid"]], ["G", "T"])

    def test_cross_build_match_selects_other_index_only_with_chains(self) -> None:
        self.install("GRCh38", start=200)
        vcf = self.sample("A", 100, "GRCh37")
        parse_source(vcf, genome_build="GRCh37")
        self.assertEqual(match_static_clinvar(vcf, genome_build="GRCh37")["status"], "requires_library_install")
        for src, tgt, start, end in (("GRCh37", "GRCh38", 0, 100), ("GRCh38", "GRCh37", 100, 0)):
            chain = chain_file_path(src, tgt)
            chain.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(chain, "wt") as handle:
                handle.write(f"chain 10 chr1 1000 + {start} {start + 400} chr1 1000 + {end} {end + 400} 1\n400\n\n")
        get_liftover.cache_clear()
        self.addCleanup(get_liftover.cache_clear)
        result = match_static_clinvar(vcf, genome_build="GRCh37")
        row = json.loads(Path(result["output"]).read_text(encoding="utf-8"))
        self.assertEqual((row["sample_variant"]["pos"], row["clinvar"]["pos"]), (100, 200))
        self.assertEqual(row["match_provenance"]["match_basis"], "liftover_exact_allele")

    def test_same_date_new_bytes_and_failed_update_keep_release_identity(self) -> None:
        self.install()
        bind_installed_clinvar(self.first, "GRCh38")
        original_path = self.attached(self.first)
        self.install(start=900)
        bind_installed_clinvar(self.second, "GRCh38")
        self.assertNotEqual(original_path, self.attached(self.second))
        self.assertEqual(query_clinvar(self.first, "1", 100, "A", "G")["count"], 1)
        self.assertEqual(query_clinvar(self.second, "1", 100, "A", "G")["count"], 0)
        self.assertEqual(stored_release(self.first, "GRCh38", include_linked=True).version, "2026-01-01")
        self.install(release="2026-02-01", count=0)
        with self.assertRaises(ValueError):
            bind_installed_clinvar(self.first, "GRCh38")
        self.assertIsNone(manager.current_clinvar_index("GRCh38"))
        self.assertEqual(self.attached(self.first), original_path)
        self.assertEqual(imported_clinvar_release(self.first)["release"], "2026-01-01")

    def test_local_replacement_uses_one_release_for_info_genes_and_rsids(self) -> None:
        source = self.install(count=1)
        shared = self.home / "older.sqlite"
        self.local_import(shared, source)
        self.local_import(self.first, self.install(release="2026-02-02", count=1, start=900))
        with connect_evidence(self.first, attach_shared=False) as db:
            db.execute("insert into metadata values('shared_evidence_db', ?)", (json.dumps(str(shared)),))
        rows = list(iter_clinvar_records_for_genes(
            self.first, ["ONE"], genome_build="GRCh38", pathogenic_labelled_only=True
        ))
        self.assertEqual([r["pos"] for r in rows], [900, 900])
        info = clinvar_info_for_alleles(self.first, [("1", 100, "A", "G"), ("1", 900, "A", "G")], genome_build="GRCh38")
        self.assertEqual([(r["clinvar_id"], r["info"]["EXTRA"]) for group in info.values() for r in group],
                         [("900", "Ω900")])
        import_clinvar_vcf(self.install(start=1200), self.first, force=True)
        self.assertEqual(self.local_counts(self.first), (261, 0, 0))
