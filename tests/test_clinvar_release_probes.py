"""A single AGI call should probe an indexed release in bounded work."""

import json
from io import StringIO

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)
from genomi.evidence import connect_evidence, import_clinvar_vcf
from genomi.evidence.store.clinvar_compaction import bind_installed_clinvar
from genomi.evidence.store.clinvar_join import _write_clinvar_active_genome_index_direct_matches
from genomi.evidence.store.connection import _ensure_schema
from tests.support.capabilities.clinvar_storage import ClinVarStorageCase


class ClinVarReleaseProbeTests(ClinVarStorageCase):
    def test_exact_join_work_is_bounded_on_local_and_managed_releases(self):
        release = self.install(count=8192)
        import_clinvar_vcf(release, self.first)
        bind_installed_clinvar(self.second, "GRCh38")
        vcf = self.home / "sample.vcf"
        vcf.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh38\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
            "chr1\t8291\t.\tA\tG\t60\tPASS\t.\tGT\t1/1\n"
        )
        path = self.home / "sample.sqlite"
        create_active_genome_index(vcf, path, source_format="vcf")
        reader = open_reader(path, need=ActiveGenomeIndexNeed.VARIANT, genome_build="GRCh38")
        for evidence in (self.first, self.second):
            with self.subTest(evidence=evidence), connect_evidence(evidence) as db:
                db.execute("pragma temp_store=file")
                _ensure_schema(db)
                db.execute("begin")
                reader.stage_clinvar_match_records(db)

                def match(handle):
                    return _write_clinvar_active_genome_index_direct_matches(
                        reader, db, handle, pass_only=True, max_records=None, genome_build="GRCh38",
                        max_evidence_per_allele=None, source_format="vcf", clinvar_sites_only=True,
                    )

                # A scan or temporary index over the release needs several VM
                # steps per allele. Count work instead of relying on wall time
                # or a particular SQLite version's EXPLAIN output.
                for automatic in (1, 0):
                    db.execute(f"pragma automatic_index={automatic}")
                    handle = StringIO()
                    ticks = 0

                    def tick():
                        nonlocal ticks
                        ticks += 1

                    db.set_progress_handler(tick, 100)
                    stats = match(handle)
                    db.set_progress_handler(None, 0)
                    self.assertLess(ticks, 100)
                    self.assertEqual(stats, {"matched_alleles": 1, "written_records": 1})
                    self.assertEqual(json.loads(handle.getvalue())["clinvar"]["clinvar_id"], "8291")
                    self.assertEqual(db.execute("pragma automatic_index").fetchone()[0], automatic)
                    handle.close()
                    with self.assertRaisesRegex(ValueError, "closed file"):
                        match(handle)
                    self.assertEqual(db.execute("pragma automatic_index").fetchone()[0], automatic)
                    self.assertTrue(db.in_transaction)
