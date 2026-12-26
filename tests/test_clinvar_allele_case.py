"""Case handling across ClinVar release ingestion, exact probes and observed alleles."""

import gzip
import json
import sqlite3
from pathlib import Path

from genomi.capabilities.variant.variant_lookup import lookup_variant
from genomi.evidence import import_clinvar_vcf, init_evidence_db, match_clinvar_variants, query_clinvar
from genomi.evidence.store.clinvar_compaction import bind_installed_clinvar
from genomi.evidence.store.clinvar_records import clinvar_info_for_alleles
from genomi.evidence.store.gather import gather_variant_evidence
from genomi.runtime.libraries import manager
from genomi.runtime.libraries.transforms import sha256_file
from genomi.runtime.sqlite_support import connect_sqlite
from tests.support.capabilities.clinvar_storage import ClinVarStorageCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


class ClinVarAlleleCaseTests(McpTrajectoryMixin, ClinVarStorageCase):
    def setUp(self):
        super().setUp()
        self.release = Path(manager.status("clinvar-grch38")["required_paths"][0])
        self.release.parent.mkdir(parents=True)
        header = (
            "##fileformat=VCFv4.2\n##reference=GRCh38\n##fileDate=20261201\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO"
        )
        with gzip.open(self.release, "wt") as handle:
            handle.write(
                header + "\n"
                "1\t101\t801\ta\tg\t.\t.\tCLNDN=Mixed_Case;RS=42\n"
                "1\t101\t802\tC\tg\t.\t.\tCLNDN=Other_ref\n"
                "1\t102\t803\tcT\ta,ctG\t.\t.\tCLNDN=Multiple\n"
                "1\t103\t804\tc\t<Custom>,<CUSTOM>\t.\t.\tCLNDN=Symbolic\n"
                "1\t104\t805\tg\tG[chrUn:1[,G[CHRUN:1[\t.\t.\tCLNDN=Breakend\n"
            )
        self.sample = self.home / "sample.vcf"
        self.sample.write_text(
            header + "\tFORMAT\tSAMPLE\n"
            "1\t101\t.\tA\tG\t.\tPASS\t.\tGT\t0/1\n"
            "1\t102\t.\tCt\tA,cTg\t.\tPASS\t.\tGT\t0/2\n"
            "1\t103\t.\tC\t<Custom>,<CUSTOM>\t.\tPASS\t.\tGT\t0/1\n"
            "1\t104\t.\tG\tG[chrUn:1[,G[CHRUN:1[\t.\tPASS\t.\tGT\t0/1\n"
        )

    def test_only_carried_alleles_match_by_variation_id_and_in_raw_vcf(self):
        self.tool("genomi.parse_source", source=str(self.sample), genome_build="GRCh38")
        result = self.tool("clinvar.query_matches", variation_ids=["801"])
        self.assertEqual(result["coverage_state"], "data_returned")
        (row,) = result["match_records"]
        self.assertEqual((row["match_basis"], row["sample_call"]["genotype"]), ("exact_allele", "0/1"))
        self.assertEqual(row["clinvar"]["conditions"], "Mixed_Case")
        expected = [
            ("801", "A", "G"),
            ("803", "CT", "CTG"),
            ("804", "C", "<Custom>"),
            ("805", "G", "G[chrUn:1["),
        ]
        records = self.tool("clinvar.query_matches")["match_records"]
        self.assertEqual(records[1]["sample_call"]["genotype_alts"], ["A", "CTG"])
        self.assertEqual(records[1]["sample_call"]["genotype"], "0/2")
        self.local_import(self.first, self.release)
        output = self.home / "matches.jsonl"
        match_clinvar_variants(self.sample, self.first, output)
        for matches in (records, [json.loads(line) for line in output.read_text().splitlines()]):
            public = [m["clinvar"] for m in matches]
            self.assertEqual([(r["clinvar_id"], r["ref"], r["alt"]) for r in public], expected)

    def test_exact_allele_queries_agree_across_imported_and_shared_indexes(self):
        self.local_import(self.first, self.release)
        bind_installed_clinvar(self.second, "GRCh38")
        for db in (self.first, self.second):
            with self.subTest(db=db):
                (row,) = query_clinvar(db, "1", 102, "ct", "CtG")["records"]
                self.assertEqual((row["ref"], row["alt"]), ("CT", "CTG"))
                probes = [("1", 101, "a", "G"), ("1", 102, "CT", "a")]
                info = clinvar_info_for_alleles(db, probes, genome_build="GRCh38")
                self.assertEqual([info[key][0]["info"]["CLNDN"] for key in probes], ["Mixed_Case", "Multiple"])
                for pos, ref, alt in ((103, "c", "<Custom>"), (104, "G", "G[chrUn:1[")):
                    result = lookup_variant(
                        chrom="1", pos=pos, ref=ref, alt=alt, db=db, include_active_genome_index=False
                    )
                    (record,) = result["public_context"]["clinvar_by_allele"]
                    self.assertEqual(record["alt"], alt)
                    evidence = gather_variant_evidence(db, "1", pos, ref, alt)
                    (hit,) = evidence["curated_evidence"]["clinvar"]["records"]
                    self.assertEqual(hit["alt"], alt)

    def test_cached_import_and_managed_index_use_current_case_rules(self):
        self.local_import(self.first, self.release)
        bind_installed_clinvar(self.second, "GRCh38")
        index = self.attached(self.second)
        for path, table in ((self.first, "clinvar_variants"), (index, "alleles")):
            with connect_sqlite(path) as db:
                db.execute(f"update {table} set ref='a', alt='g' where clinvar_id = '801'")
                db.execute("delete from metadata where key = 'clinvar_normalized_sequences'")
        # This is a valid published index of the same release with stale allele keys.
        digest = sha256_file(index)
        index.with_suffix(".sqlite.sha256").write_text(digest)
        (hit,) = query_clinvar(self.second, "1", 101, "A", "G")["records"]
        self.assertEqual((hit["clinvar_id"], hit["ref"], hit["alt"]), ("801", "A", "G"))
        self.assertEqual(sha256_file(index), digest)
        for status in ("completed", "cached"):
            self.assertEqual(import_clinvar_vcf(self.release, self.first)["status"], status)
            self.assertEqual(bind_installed_clinvar(self.second, "GRCh38")["status"], status)
            for db in (self.first, self.second):
                (row,) = query_clinvar(db, "1", 101, "A", "G")["records"]
                self.assertEqual(row["clinvar_id"], "801")
                result = lookup_variant(rsid="rs42", db=db, include_active_genome_index=False)
                (linked,) = result["public_context"]["clinvar_by_rsid"]
                self.assertEqual((linked["ref"], linked["alt"]), ("A", "G"))

    def test_read_only_probes_and_failed_materialization_leave_import_intact(self):
        self.local_import(self.first, self.release)
        source = self.release.read_bytes()
        init_evidence_db(self.second)
        with connect_sqlite(self.second) as db:
            db.execute("insert into metadata values('shared_evidence_db', ?)", (json.dumps(str(self.first)),))
        with connect_sqlite(self.first) as db:
            db.execute("update clinvar_variants set ref='a', alt='g' where clinvar_id = '801'")
            db.execute("delete from metadata where key = 'clinvar_normalized_sequences'")
            db.execute("""
                create trigger reject_marker before insert on metadata
                when new.key = 'clinvar_normalized_sequences' begin select raise(abort, 'interrupted'); end
            """)
        for db in (self.first, self.second):
            (row,) = query_clinvar(db, "1", 101, "A", "G")["records"]
            self.assertEqual(row["clinvar_id"], "801")
        result = lookup_variant(chrom="1", pos=101, ref="a", alt="g", db=self.first, include_active_genome_index=False)
        (hit,) = result["public_context"]["clinvar_by_allele"]
        self.assertEqual((hit["ref"], hit["alt"]), ("A", "G"))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "interrupted"):
            import_clinvar_vcf(self.release, self.first)
        sql = "select ref, alt from clinvar_variants where clinvar_id = '801'"
        with connect_sqlite(self.first) as db:
            self.assertEqual(tuple(db.execute(sql).fetchone()), ("a", "g"))
            db.execute("drop trigger reject_marker")
        result = match_clinvar_variants(self.sample, self.second, self.home / "matched.jsonl")
        self.assertEqual(result["stats"]["written_records"], 4)
        with connect_sqlite(self.first) as db:
            self.assertEqual(tuple(db.execute(sql).fetchone()), ("A", "G"))
        self.assertEqual(self.release.read_bytes(), source)
