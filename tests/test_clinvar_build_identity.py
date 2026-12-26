"""A ClinVar release must agree with its selected assembly before matching."""

import gzip
import json
from pathlib import Path

from genomi.evidence import import_clinvar_vcf, query_clinvar, query_genotype_support
from genomi.evidence.store.clinvar_index import IncompleteClinVarRelease
from genomi.runtime.libraries import manager
from genomi.runtime.libraries.transforms import sha256_file
from genomi.runtime.sqlite_support import connect_sqlite
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

QUERY = "clinvar.query_matches"
COLUMNS = "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO"


class ClinVarBuildTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def parse(self, build):
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        path = self.genomi_home / f"{build}.vcf"
        path.write_text(
            f"##fileformat=VCFv4.2\n##reference={build}\n{COLUMNS}\tFORMAT\tS\n"
            "chr16\t101\t.\tTGA\tTAA\t.\tPASS\t.\tGT\t0/1\n"
            "chr16\t200\t.\tC\tT\t.\tPASS\t.\tGT\t0/1\n"
        )
        self.tool("genomi.parse_source", source=str(path), genome_build=build)

    def install(self, build, header):
        path = Path(manager.status(f"clinvar-{build.lower()}")["required_paths"][0])
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt") as out:
            out.write(
                f"##fileformat=VCFv4.2\n##source=ClinVar\n{header}{COLUMNS}\n"
                "16\t102\t11\tG\tA\t.\t.\tCLNSIG=Benign\n"
                "16\t200\t12\tC\tT\t.\t.\tCLNSIG=Benign\n"
            )
        return path

    def assert_blocked(self, build, **params):
        for options in ({}, {"include_trimmed_sample_alleles": True}):
            result = self.tool(QUERY, **options, **params)
            self.assertEqual(result["status"], "source_unavailable")
            self.assertEqual(result["reason"], "incomplete_clinvar_release")
            self.assertEqual(result["library"], f"clinvar-{build.lower()}")
            self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
            self.assertFalse(result["evidence_envelope"]["negative_inference"]["allowed"])

    def test_mislabeled_release_blocks_exact_and_trimmed_matches_in_both_directions(self):
        for build, correct, wrong in (
            ("GRCh38", "Hg38", ("grch37", "hg19", "37", "file:///refs/gRcH37.p13.fa")),
            ("GRCh37", "HG19", ("GRCH38", "hG38", "38", "file:///refs/hs38DH.fa")),
        ):
            self.parse(build)
            self.install(build, f"##reference={correct}\n")
            (exact,) = self.tool(QUERY)["match_records"]
            self.assertEqual(exact["match_basis"], "exact_allele")
            hits = self.tool(QUERY, include_trimmed_sample_alleles=True)["match_records"]
            self.assertEqual({r["clinvar"]["clinvar_id"]: r["match_basis"] for r in hits},
                             {"11": "trimmed_sample_allele", "12": "exact_allele"})
            for label in wrong:
                with self.subTest(build=build, label=label):
                    self.install(build, f"##reference={label}\n")
                    self.assert_blocked(build)

    def test_all_assembly_declarations_must_agree(self):
        for header in (
            "##reference=hg38\n##reference=hg19\n",
            "##reference=GRCh38 (hg19)\n",
            "##reference=GRCh38\n##assembly=37\n",
            "##referenceInfo=hs37d5.fa\n",
            "##contig=<ID=1>\n##contig=<ID=16,length=90354753>\n",
        ):
            with self.subTest(header=header):
                path = self.install("GRCh38", header)
                with self.assertRaises(IncompleteClinVarRelease):
                    manager.materialize_clinvar_index("GRCh38")
                with self.assertRaises(IncompleteClinVarRelease):
                    import_clinvar_vcf(path, self.genomi_home / "local.sqlite")

    def test_missing_and_uninformative_labels_do_not_override_the_library(self):
        for header in ("", "##source=hg19\n", "##reference=file:///37/sampleGRCh37.fa\n",
                       "##reference=hg190.fa\n", "##reference=38\n##assembly=Hg38\n"):
            with self.subTest(header=header):
                self.install("GRCh38", header)
                result = manager.materialize_clinvar_index("GRCh38")
                self.assertEqual(result["metadata"]["clinvar_genome_build"], "GRCh38")
                self.assertEqual(manager.materialize_clinvar_index("GRCh38")["status"], "cached")

    def test_cached_release_checks_declarations_omitted_from_the_summary(self):
        self.parse("GRCh38")
        self.install("GRCh38", "##reference=GRCh38\n")
        manager.materialize_clinvar_index("GRCh38")
        original = manager.clinvar_index_path("GRCh38", manager.installed_clinvar_digest("GRCh38"))
        # Model an index built from the first declaration alone. Its stored
        # source digest and checksum are correct for the contradictory release.
        self.install("GRCh38", "##reference=GRCh38\n##reference=hg19\n")
        digest = manager.installed_clinvar_digest("GRCh38")
        cached = manager.clinvar_index_path("GRCh38", digest)
        cached.write_bytes(original.read_bytes())
        with connect_sqlite(cached) as db:
            db.execute("update metadata set value=? where key='clinvar_source_sha256'", (json.dumps(digest),))
        cached.with_suffix(".sqlite.sha256").write_text(sha256_file(cached))
        self.assert_blocked("GRCh38")

    def test_previously_imported_mislabeled_headers_cannot_return_cached_matches(self):
        self.parse("GRCh38")
        path = self.install("GRCh38", "##reference=GRCh38\n")
        digest = manager.installed_clinvar_digest("GRCh38")
        self.tool(QUERY)
        index = manager.clinvar_index_path("GRCh38", digest)
        custom = self.genomi_home / "custom.sqlite"
        import_clinvar_vcf(path, custom)
        for database in (index, custom):
            with connect_sqlite(database) as db:
                db.execute("update metadata set value=? where key='clinvar_source_header'",
                           (json.dumps({"reference": "hG19"}),))
        index.with_suffix(".sqlite.sha256").write_text(sha256_file(index))
        self.assertIsNone(manager.verified_clinvar_index("GRCh38", digest))
        with self.assertRaises(IncompleteClinVarRelease):
            import_clinvar_vcf(path, custom)
        with self.assertRaises(IncompleteClinVarRelease):
            query_clinvar(custom, "16", 102, "G", "A")
        self.assertEqual(query_genotype_support(custom, "16", 102, "G", "A")["count"], 0)
        path.unlink()
        self.assert_blocked("GRCh38", db=str(custom))
        corrected = self.install("GRCh38", "##reference=hg38\n")
        self.assertEqual(import_clinvar_vcf(corrected, custom, force=True)["status"], "completed")
        self.assertEqual(query_clinvar(custom, "16", 102, "G", "A")["count"], 1)
