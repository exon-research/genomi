"""Public release annotations stay attached to their own matched VCF records."""

import gzip
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from genomi.evidence import (
    fetch_gene_evidence,
    gather_variant_evidence,
    import_clinvar_vcf,
    init_evidence_db,
    match_clinvar_variants,
    summarize_clinvar_matches,
)
from genomi.evidence.store.clinvar_compaction import bind_installed_clinvar
from genomi.evidence.store.clinvar_records import iter_clinvar_matches
from genomi.runtime.liftover import chain_file_path, get_liftover
from genomi.runtime.sqlite_support import connect_sqlite
from genomi.tables import GenomeTables
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

QUERY = "clinvar.query_matches"
COLUMNS = "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO"
HEADER = "##fileformat=VCFv4.2\n##reference=GRCh38\n"
FIELDS = ["CLNACC", "ORIGIN", "DB", "RAW", "NOTE_DB", "Archive", "archive", "HIDDEN", "GT", "DP"]
COMPACT = {"RS": "713", "AF_TGP": "0.1000,."}


def annotations(i, release="A"):
    return {
        "CLNACC": f"RCV{i:09d}.1|RCV{i + 1000:09d}.2",
        "ORIGIN": f".,{i:03d}",
        "RAW": f"{release}%3B{i}=x",
        "NOTE_DB": "public",
        "Archive": ".",
        **({"DB": True, "archive": "present"} if i % 2 else {}),
    }


class ClinVarMatchInfoTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        self.library.parent.mkdir(parents=True)
        self.db = self.genomi_home / "local.sqlite"
        self.vcf = self.genomi_home / "calls.vcf"
        self.vcf.write_text(
            HEADER + COLUMNS + "\tFORMAT\tPRIVATE_SAMPLE\n"
            "chr1\t100\trs999\tA\tC,G\t60\tPASS\tHIDDEN=PRIVATE_INFO;RAW=PRIVATE_RAW;DB\tGT:DP\t0/2:20\n"
            "chr1\t201\t.\tAC\tAT\t60\tPASS\tHIDDEN=PRIVATE_INFO\tGT\t0/1\n"
        )
        self.tool("genomi.parse_source", source=str(self.vcf), genome_build="GRCh38")
        self.release()

    def release(self, label="A"):
        with gzip.open(self.library, "wt") as out:
            out.write(HEADER + "##fileDate=20260102\n##source=ClinVar\n" + COLUMNS + "\n")
            # Repeated or absent Variation IDs, no Allele IDs, and more than one
            # compressed block. Every first ALT is unobserved in the sample.
            for i in reversed(range(1, 70)):
                variation = "." if i <= 65 else "72"
                fields = {**COMPACT, **annotations(i, label)}
                info = ";".join(key if value is True else f"{key}={value}" for key, value in fields.items())
                out.write(f"1\t100\t{variation}\tA\tC,G\t.\t.\tCLNSIG=Pathogenic;GENEINFO=DEMO:1;{info}\n")
            out.write("1\t202\t.\tC\tT\t.\t.\tCLNACC=RCV000999.1;GENEINFO=TRIM:2\n")

    def test_mcp_export_and_continuation_read_the_same_source_projection(self):
        output = self.genomi_home / "selected.jsonl"
        filters = {"rsids": ["rs713"], "info_fields": FIELDS}
        result = self.tool(QUERY, output=str(output), **filters)
        self.assertEqual(result["match_records_export"]["sha256"], hashlib.sha256(output.read_bytes()).hexdigest())
        self.assertEqual(result["page"]["total"], 69)
        exported = [json.loads(line) for line in output.read_bytes().splitlines()]
        self.assertEqual([r["clinvar"]["info"] for r in exported], [annotations(i) for i in range(1, 70)])
        self.assertEqual({r["clinvar"]["alt"] for r in exported}, {"G"})
        self.assertFalse(b"PRIVATE_" in output.read_bytes())
        visible = []
        while True:
            envelope = result["evidence_envelope"]
            self.assertEqual(envelope["query_scope"]["info_fields"], FIELDS)
            self.assertFalse("PRIVATE_" in json.dumps(result))
            visible.extend(result["match_records"])
            if not result["page"]["remaining"]:
                break
            (action,) = envelope["next_actions"]
            self.assertEqual(action["params"]["info_fields"], FIELDS)
            result = self.tool(QUERY, **action["params"])
        self.assertEqual(visible, exported)

    def test_literal_ids_and_omission_are_independent_of_record_selection(self):
        # Once the full match is cached, an INFO projection must not repeat the join.
        before = self.tool(QUERY)
        self.assertEqual(before["match_records"][0]["clinvar"]["info"], COMPACT)
        with patch(
            "genomi.evidence.store.clinvar_match._write_clinvar_active_genome_index_direct_matches",
            side_effect=AssertionError("unexpected rematch"),
        ):
            result = self.tool(QUERY, variation_ids=["72"], info_fields=["Archive", "archive", "DB"])
            pair = [{"Archive": "."}, {"Archive": ".", "archive": "present", "DB": True}]
            self.assertEqual(
                [r["clinvar"]["info"] for r in result["match_records"]],
                pair * 2,
            )
            with GenomeTables() as genome:
                table = genome.query_matches(info_fields=["archive", "GT", "HIDDEN"])
                self.assertEqual(
                    [r["clinvar"]["info"] for r in table],
                    [{"archive": "present"} if i % 2 else {} for i in range(1, 70)],
                )
            self.assertEqual(self.tool(QUERY)["match_records"], before["match_records"])
        result = self.tool(QUERY, include_trimmed_sample_alleles=True, genes=["TRIM"], info_fields=["CLNACC"])
        (trimmed,) = result["match_records"]
        self.assertEqual(trimmed["match_basis"], "trimmed_sample_allele")
        self.assertEqual(trimmed["clinvar"]["info"], {"CLNACC": "RCV000999.1"})

    def test_cursor_binds_to_field_selection_and_release_bytes(self):
        result = self.tool(QUERY, info_fields=["Archive", "RAW"])
        (action,) = result["evidence_envelope"]["next_actions"]
        params = dict(action["params"])
        params.pop("info_fields")
        for change in ({}, {"info_fields": ["archive", "RAW"]}, {"info_fields": ["RAW"]}):
            self.assertEqual(self.tool(QUERY, error=True, **params, **change)["error"], "invalid_params")
        self.release("B")
        self.assertEqual(self.tool(QUERY, error=True, **action["params"])["error"], "invalid_params")
        updated = self.tool(QUERY, info_fields=["RAW"])
        self.assertEqual(updated["match_records"][0]["clinvar"]["info"], {"RAW": "B%3B1=x"})

    def test_lifted_match_keeps_the_native_call_and_the_projected_release_record(self):
        source = self.genomi_home / "grch37.vcf"
        source.write_text(self.vcf.read_text().replace("GRCh38", "GRCh37").replace("1\t100\t", "1\t90\t"))
        self.tool("genomi.parse_source", source=str(source), genome_build="GRCh37")
        for src, dst, start, end in (("GRCh37", "GRCh38", 0, 10), ("GRCh38", "GRCh37", 10, 0)):
            chain = chain_file_path(src, dst)
            chain.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(chain, "wt") as out:
                out.write(f"chain 10 chr1 1000 + {start} {start + 400} chr1 1000 + {end} {end + 400} 1\n400\n\n")
        get_liftover.cache_clear()
        self.addCleanup(get_liftover.cache_clear)
        result = self.tool(QUERY, info_fields=["CLNACC"], variation_ids=["72"])
        self.assertEqual(result["clinvar_release"]["genome_build"], "GRCh38")
        hits = result["match_records"]
        self.assertEqual(
            [r["clinvar"]["info"]["CLNACC"] for r in hits], [annotations(i)["CLNACC"] for i in range(66, 70)]
        )
        for row in hits:
            self.assertEqual((row["sample_call"]["pos"], row["clinvar"]["pos"]), (90, 100))
            self.assertEqual(row["liftover"]["source_build"], "GRCh37")
            self.assertEqual(row["liftover"]["target_build"], "GRCh38")

    def test_invalid_projection_does_not_open_an_output(self):
        path = self.genomi_home / "invalid.jsonl"
        for fields in (
            [],
            [""],
            ["DB", "DB"],
            ["*"],
            ["a/b"],
            ["GT:DP"],
            ["DB "],
            ["DB\n"],
            ["RS;DB"],
            ["x" * 181],
            ["FIELD" + str(i) for i in range(101)],
            [None],
            "DB",
        ):
            with self.subTest(fields=fields):
                result = self.tool(QUERY, error=True, output=str(path), info_fields=fields)
                self.assertEqual(result["error"], "invalid_params")
                self.assertFalse(path.exists())

    def test_presentation_treats_info_ids_literally_and_redacts_local_paths(self):
        with gzip.open(self.library, "wt") as out:
            out.write(
                HEADER + COLUMNS + "\n1\t100\t.\tA\tG\t.\t.\t"
                "DB;RAW=/tmp/PRIVATE_RECORD;NOTE_DB=prefix=/tmp/PRIVATE_RECORD;I.1=x;1000G\n"
            )
        result = self.tool(QUERY, info_fields=["DB", "RAW", "NOTE_DB", "I.1", "1000G"])
        (record,) = result["match_records"]
        self.assertEqual(
            record["clinvar"]["info"],
            {
                "DB": True,
                "RAW": "[omitted_local_path]",
                "NOTE_DB": "prefix=[omitted_local_path]",
                "I.1": "x",
                "1000G": True,
            },
        )
        self.assertFalse("PRIVATE_" in json.dumps(result))

    def test_output_writers_preserve_the_original_callset_and_release(self):
        for operation in ("clinvar.match_variants", "clinvar.scan_candidates", QUERY):
            for target in (self.vcf, self.library):
                with self.subTest(operation=operation, target=target.name):
                    original = target.read_bytes()
                    options = {} if operation == QUERY else {"force": True}
                    result = self.tool(operation, error=True, output=str(target), **options)
                    self.assertEqual(result["error"], "row_export_failed" if operation == QUERY else "needs_input")
                    self.assertEqual(target.read_bytes(), original)
        self.assertEqual(self.tool(QUERY, info_fields=["RAW"])["page"]["total"], 69)

    def test_scan_protects_each_member_of_a_grouped_intake(self):
        other = self.genomi_home / "other.vcf"
        other.write_text(HEADER + COLUMNS + "\tFORMAT\tPRIVATE_SAMPLE\n1\t400\t.\tC\tT\t.\tPASS\t.\tGT\t0/1\n")
        original = other.read_bytes()
        source = {"members": [{"path": str(path)} for path in (self.vcf, other)], "confirm_same_sample": True}
        self.tool("genomi.parse_source", source=source, genome_build="GRCh38")
        blocked = self.tool("clinvar.scan_candidates", error=True, output=str(other))
        self.assertEqual(blocked["error"], "needs_input")
        self.assertEqual(other.read_bytes(), original)

    def test_import_path_is_protected_even_when_it_is_an_output_sidecar(self):
        output = self.genomi_home / "selected"
        reference = Path(f"{output}.genomi-manifest.json")
        reference.write_bytes(gzip.decompress(self.library.read_bytes()))
        self.library.unlink()
        original = reference.read_bytes()
        import_clinvar_vcf(reference, self.db)
        with self.assertRaisesRegex(ValueError, "separate from the evidence inputs"):
            match_clinvar_variants(self.vcf, self.db, output)
        for operation in ("clinvar.match_variants", "clinvar.scan_candidates"):
            result = self.tool(operation, error=True, db=str(self.db), output=str(output))
            self.assertEqual(result["error"], "needs_input")
            self.assertEqual(reference.read_bytes(), original)
            self.assertFalse(output.exists())

    def test_sample_columns_in_a_managed_reference_block_the_export(self):
        with gzip.open(self.library, "wt") as out:
            out.write(self.vcf.read_text())
        output = self.genomi_home / "sample-reference.jsonl"
        result = self.tool(QUERY, info_fields=["HIDDEN", "RAW", "DB"], output=str(output))
        self.assertEqual(result["status"], "source_unavailable")
        self.assertEqual(result["reason"], "incomplete_clinvar_release")
        self.assertFalse("PRIVATE_" in json.dumps(result))
        self.assertFalse(output.exists())

    def test_direct_match_preserves_the_release_while_ordinary_readers_stay_compact(self):
        bind_installed_clinvar(self.db, "GRCh38")
        matches = self.genomi_home / "matches.jsonl"
        match_clinvar_variants(self.vcf, self.db, matches)
        public = [row["clinvar"]["info"] for row in iter_clinvar_matches(matches, full_info=True)]
        self.assertEqual(
            public,
            [{"CLNSIG": "Pathogenic", "GENEINFO": "DEMO:1", **COMPACT, **annotations(i)} for i in range(1, 70)],
        )
        gene = fetch_gene_evidence("DEMO", self.db, matches_path=matches)
        variant = gather_variant_evidence(self.db, "1", 100, "A", "G", matches_path=matches)
        summary = json.loads(Path(summarize_clinvar_matches(matches)["output"]).read_bytes())
        for rows in (
            list(iter_clinvar_matches(matches)),
            gene["sample_matches"]["records"],
            variant["sample_observation"]["records"],
            summary["strict_pathogenic_or_likely_pathogenic_examples"],
        ):
            self.assertTrue(rows)
            self.assertTrue(all(row["clinvar"]["info"] == COMPACT for row in rows))

    def test_manual_import_uses_the_verified_stored_rows_without_reopening_the_source(self):
        reference = self.library.rename(self.genomi_home / "archive.vcf.gz")
        import_clinvar_vcf(reference, self.db)
        digest = hashlib.sha256(reference.read_bytes()).hexdigest()
        reference.unlink()
        matches = self.genomi_home / "direct.jsonl"
        match_clinvar_variants(self.vcf, self.db, matches)
        self.assertEqual(
            [r["clinvar"]["info"]["CLNACC"] for r in iter_clinvar_matches(matches, full_info=True)],
            [annotations(i)["CLNACC"] for i in range(1, 70)],
        )
        result = self.tool(QUERY, db=str(self.db), info_fields=FIELDS)
        self.assertEqual(result["clinvar_release"]["source_sha256"], digest)
        self.assertEqual(result["match_records"][0]["clinvar"]["info"], annotations(1))
        (action,) = result["evidence_envelope"]["next_actions"]
        self.assertEqual(action["required_params"], ["db"])
        page = self.tool(QUERY, db=str(self.db), **action["params"])
        self.assertEqual(page["match_records"][0]["clinvar"]["info"], annotations(26))
        linked = self.genomi_home / "linked.sqlite"
        init_evidence_db(linked)
        with connect_sqlite(linked) as db:
            db.execute("insert into metadata values ('shared_evidence_db', ?)", (json.dumps(str(self.db)),))
        other = self.tool(QUERY, db=str(linked), info_fields=FIELDS)
        self.assertEqual(other["clinvar_release"], result["clinvar_release"])
        self.assertEqual(other["match_records"], result["match_records"])
        self.assertEqual(
            self.tool(QUERY, error=True, db=str(linked), **action["params"])["error"], "invalid_params"
        )

    def test_unverified_import_cannot_supply_arbitrary_annotations(self):
        reference = self.library.rename(self.genomi_home / "archive.vcf.gz")
        import_clinvar_vcf(reference, self.db)
        with connect_sqlite(self.db) as db:
            db.execute("delete from metadata where key = 'clinvar_source_sha256'")
        output = self.genomi_home / "unverified.jsonl"
        blocked = self.tool(QUERY, db=str(self.db), genes=["ABSENT"], info_fields=["RAW"], output=str(output))
        self.assertEqual(blocked["status"], "source_unavailable")
        self.assertEqual(blocked["reason"], "unverified_clinvar_release")
        self.assertEqual(blocked["evidence_envelope"]["finding_state"], "not_assessed")
        self.assertFalse(output.exists())
        result = self.tool(QUERY, db=str(self.db))
        self.assertEqual(result["match_records"][0]["clinvar"]["info"], COMPACT)
