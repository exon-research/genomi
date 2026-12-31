"""Source-level match evidence stays tied to one approved sample and public release."""

import gzip
import hashlib
import json
import os
from unittest.mock import patch

from genomi.evidence import import_clinvar_vcf, init_evidence_db
from genomi.runtime import context
from genomi.runtime.sqlite_support import connect_sqlite
from genomi.tables import GenomeTables
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

QUERY = "clinvar.query_matches"


def advance(result):
    (action,) = result["evidence_envelope"]["next_actions"]
    return action["params"]


class ClinVarMatchQueryTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        self.library.parent.mkdir(parents=True)
        self._release()
        self._parse("first", "0|1")

    def _release(self, change="not_provided"):
        with gzip.open(self.library, "wt") as handle:
            handle.write("##fileformat=VCFv4.2\n##fileDate=20260312\n##source=ClinVar\n")
            handle.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n")
            for i in range(1, 60):
                significance = "Benign" if i % 2 else "Uncertain_significance"
                if i == 57:
                    significance = change
                # First 25 refer to one allele. The final two sample calls fail quality.
                label = "Beta_Spectrum-2|Other" if i == 57 else "Alpha_Spectrum"
                label = {3: "Alpha_Spectrum%3B_type_2", 4: r"Alpha_Spectrum\x2c_type_2"}.get(i, label)
                symbol = "DEMO2" if i == 2 else "DEMO"
                handle.write(
                    f"2\t{max(25, i)}\t{1000 + i}\tA\tG\t.\t.\tALLELEID={3000 + i};CLNSIG={significance};"
                    f"CLNREVSTAT=criteria_provided,_single_submitter;GENEINFO={symbol}:9;CLNDN={label};"
                    f"CLNDISDB=MedGen:C{i},MONDO:MONDO:{500 + i};RS={4000 + i};AF_TGP=0.007;"
                    "CLNSIGCONF=Benign(2);MC=SO:0001583|missense_variant\n"
                )

    def _parse(self, name, genotype):
        vcf = self.genomi_home / f"{name}.vcf"
        with vcf.open("w") as handle:
            handle.write(
                "##fileformat=VCFv4.2\n##reference=GRCh38\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tPRIVATE_PERSON\n"
            )
            for pos in range(25, 60):
                ft = "weak" if pos == 58 else "PASS"
                status = "LowQual" if pos == 59 else "PASS"
                handle.write(
                    f"2\t{pos}\trs{9000 + pos}\tA\tG\t60\t{status}\tHIDDEN=PRIVATE_INFO\tGT:DP:GQ:FT\t{genotype}:22:0:{ft}\n"
                )
        self.tool("genomi.parse_source", source=str(vcf), genome_build="GRCh38")

    def test_table_iterates_all_matches_and_keeps_the_release(self):
        with GenomeTables() as genome:
            table = genome.query_matches(genes=["DEMO"])
            self.assertEqual(table.result["page"]["total"], len(table))
            self.assertEqual([r["match_number"] for r in table], [1, *range(3, 58)])
            self.assertEqual(table.result["clinvar_release"], self.tool(QUERY)["clinvar_release"])
            self.assertEqual(table.result["agi_snapshot_id"], genome.agi_snapshot_id)
            empty = genome.query_matches(genes=["NOWHERE"])
            self.assertEqual((len(empty), list(empty)), (0, []))

    def test_export_is_complete_unpaginated_and_uses_the_same_filtered_records(self):
        path = self.genomi_home / "rows.jsonl"
        page = self.tool(QUERY, genes=["DEMO"], output=str(path))
        receipt = page["match_records_export"]
        self.assertEqual(receipt, {
            "row_count": 56,
            "size_bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        expected = page["match_records"][:]
        while page["page"]["remaining"]:
            page = self.tool(QUERY, **advance(page))
            expected.extend(page["match_records"])
        self.assertEqual(rows, expected)
        self.assertEqual([r["match_number"] for r in rows], [1, *range(3, 58)])
        failed = self.tool(QUERY, output=str(path), error=True)
        self.assertEqual(failed["error"], "row_export_failed")
        self.assertEqual(receipt["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_empty_export_and_disallow_continuation(self):
        path = self.genomi_home / "none.jsonl"
        response = self.tool(QUERY, output=str(path), **advance(self.tool(QUERY)), error=True)
        self.assertEqual(response["error"], "invalid_params")
        self.assertFalse(path.exists())
        result = self.tool(QUERY, genes=["NOWHERE"], output=str(path))
        self.assertEqual(result["coverage_state"], "in_scope_empty")
        self.assertEqual(result["match_records_export"]["row_count"], 0)
        self.assertEqual(path.read_bytes(), b"")

    def test_revocation_during_export_cancels_publication(self):
        from genomi.operations import call_operation
        from genomi.runtime.row_export import RowWriter

        path = self.genomi_home / "interrupted.jsonl"
        agi_id = context.active_accessible_agi_record()["agi_id"]
        write = RowWriter.write

        def revoke(writer, row):
            write(writer, row)
            if writer.count == 35:
                call_operation("active_genome_index.revoke_access", {"agi_id": agi_id})

        with patch.object(RowWriter, "write", revoke):
            result = self.tool(QUERY, output=str(path), error=True)
        self.assertEqual(result["error"], "active_genome_index_approval_required")
        self.assertFalse(path.exists())

    def test_read_every_observation_including_unclassified_and_overlapping_sources(self):
        result = self.tool(QUERY)
        records = []
        for width in (25, 25, 7):
            self.assertEqual(
                result["page"],
                {
                    "offset": len(records),
                    "total": 57,
                    "emitted": width,
                    "remaining": 57 - len(records) - width,
                },
            )
            self.assertEqual(len(result["match_records"]), width)
            self.assertEqual(result["coverage_state"], "data_returned")
            envelope = result["evidence_envelope"]
            self.assertTrue(envelope["active_genome_index_context"]["used"])
            self.assertFalse(envelope["negative_inference"]["allowed"])
            self.assertEqual(envelope["answer_readiness"], "scoped_answer_only")
            self.assertFalse(
                any(s in json.dumps(result) for s in ("PRIVATE_PERSON", "PRIVATE_INFO", str(self.genomi_home)))
            )
            records.extend(result["match_records"])
            if result["page"]["remaining"]:
                result = self.tool(QUERY, **advance(result))
        self.assertFalse(result["evidence_envelope"].get("next_actions"))
        self.assertEqual([r["match_number"] for r in records], list(range(1, 58)))
        self.assertEqual(sorted(int(r["clinvar"]["clinvar_id"]) for r in records), list(range(1001, 1058)))
        common = [r for r in records if r["sample_call"]["pos"] == 25]
        self.assertEqual(len(common), 25)
        self.assertEqual(
            {r["clinvar"]["clinical_significance"] for r in common}, {"Uncertain_significance", "Benign"}
        )
        self.assertEqual({r["match_basis"] for r in records}, {"exact_allele"})

    def test_source_selection_is_before_paging_and_never_mixes_records(self):
        filters = dict(
            condition_terms=["beta spectrum"],
            genes=["Other", "demo"],
            condition_ids=["MONDO:557"],
            variation_ids=["1057"],
            rsids=["rs4057"],
        )
        result = self.tool(QUERY, **filters)
        self.assertEqual(result["page"]["total"], 1)
        (record,) = result["match_records"]
        public = record["clinvar"]
        self.assertEqual(public["clinical_significance"], "not_provided")
        self.assertEqual(public["conditions"], "Beta_Spectrum-2|Other")
        self.assertEqual(public["condition_identifiers"], "MedGen:C57,MONDO:MONDO:557")
        self.assertEqual(public["variation_url"], "https://www.ncbi.nlm.nih.gov/clinvar/variation/1057/")
        self.assertEqual(public["reported_genes"], [{"symbol": "DEMO", "ncbi_gene_id": "9"}])
        self.assertEqual(public["info"]["CLNSIGCONF"], "Benign(2)")
        self.assertEqual(float(public["info"]["AF_TGP"]), 0.007)
        self.assertEqual(record["sample_call"]["rsid"], "rs9057")
        self.assertEqual(record["sample_call"]["genotype"], "0|1")
        self.assertEqual(record["sample_call"]["genotype_quality"], 0)
        for criteria in (
            {"condition_ids": ["MedGen:C5"], "genes": ["DEMO2"]},
            {"genes": ["demo"], "variation_ids": ["1002"]},
            {"condition_terms": ["Spectrum 2 other"]},
            {"condition_terms": ["Alph"]},
            {"condition_ids": ["MedGen:C0"]},
            {"rsids": ["rs9057"]},
            {"variation_ids": ["3057"]},
        ):
            with self.subTest(criteria=criteria):
                result = self.tool(QUERY, **criteria)
                self.assertEqual(result["coverage_state"], "in_scope_empty")
                self.assertEqual(result["page"]["total"], 0)
                self.assertEqual(result["evidence_envelope"]["finding_state"], "not_observed_in_consulted_scope")
                self.assertFalse(result["evidence_envelope"]["negative_inference"]["allowed"])

    def test_alternative_spellings_keep_the_original_selection_across_pages(self):
        filters = {
            "genes": ["other", "demo", "DEMO"],
            "condition_terms": ["absent", "Alpha%20SPECTRUM", "alpha spectrum"],
            "condition_ids": ["mondo:MONDO:503", *(f"MONDO:{n}" for n in range(504, 534))],
            "variation_ids": [str(n) for n in range(1001, 1036)],
            "rsids": [f"RS{n}" for n in range(4002, 4035)],
            "info_fields": ["AF_TGP"],
        }
        first = self.tool(QUERY, **filters)
        self.assertEqual(first["page"], {"offset": 0, "emitted": 25, "total": 31, "remaining": 6})
        params = advance(first)
        self.assertEqual({k: params[k] for k in filters}, filters)
        second = self.tool(QUERY, **params)
        self.assertEqual(second["page"], {"offset": 25, "emitted": 6, "total": 31, "remaining": 0})
        rows = first["match_records"] + second["match_records"]
        self.assertEqual(sorted(int(r["clinvar"]["clinvar_id"]) for r in rows), list(range(1003, 1034)))
        self.assertTrue(all(r["clinvar"]["info"] == {"AF_TGP": "0.007"} for r in rows))

    def test_search_escaped_punctuation_preserves_source_text(self):
        result = self.tool(QUERY, condition_terms=["alpha spectrum type 2"])
        self.assertEqual(
            {row["clinvar"]["conditions"] for row in result["match_records"]},
            {"Alpha_Spectrum%3B_type_2", r"Alpha_Spectrum\x2c_type_2"},
        )

    def test_continuation_is_bound_to_filters_session_and_release_bytes(self):
        first = self.tool(QUERY, genes=["demo"])
        params = advance(first)
        self.assertEqual(params["genes"], ["demo"])
        self.assertEqual(self.tool(QUERY, **params)["page"]["offset"], 25)
        for change in (
            {"cursor": "invalid"},
            {"cursor": "0" + params["cursor"]},
            {"genes": ["DEMO2"]},
            {"condition_terms": ["alpha"]},
        ):
            self.assertEqual(self.tool(QUERY, error=True, **{**params, **change})["error"], "invalid_params")
        with patch.dict(os.environ, GENOMI_SESSION_ID="second-reader"):
            context.approve_agi_access(agi_id=params["agi_id"])
            self.assertEqual(self.tool(QUERY, error=True, **params)["error"], "invalid_params")
        self._release("Pathogenic")
        self.assertEqual(self.tool(QUERY, error=True, **params)["error"], "invalid_params")
        fresh = self.tool(QUERY, variation_ids=["1057"])
        self.assertEqual(fresh["match_records"][0]["clinvar"]["clinical_significance"], "Pathogenic")
        self.assertNotEqual(first["clinvar_release"]["source_sha256"], fresh["clinvar_release"]["source_sha256"])

    def test_custom_store_and_active_sample_switch_require_original_authority(self):
        db = self.genomi_home / "custom.sqlite"
        init_evidence_db(db)
        first = self.tool(QUERY, db=str(db))
        (action,) = first["evidence_envelope"]["next_actions"]
        self.assertEqual(action["required_params"], ["db"])
        self.assertFalse(str(db) in json.dumps(first))
        params = action["params"]
        self.assertEqual(self.tool(QUERY, error=True, **params)["error"], "invalid_params")
        self._parse("other", "1/1")
        result = self.tool(QUERY, db=str(db), **params)
        self.assertEqual({r["sample_call"]["genotype"] for r in result["match_records"]}, {"0|1"})
        context.revoke_agi_access(agi_id=params["agi_id"])
        denied = self.tool(QUERY, db=str(db), error=True, **params)
        self.assertEqual(denied["error"], "active_genome_index_approval_required")

    def test_meaningless_filter_never_broadens_to_all_genome_matches(self):
        for invalid in (
            {"condition_terms": []},
            {"condition_terms": ["  "]},
            {"condition_terms": ["---"]},
            {"condition_ids": ["56"]},
            {"genes": [""]},
            {"variation_ids": ["rs1"]},
            {"rsids": ["0"]},
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.tool(QUERY, error=True, **invalid)["error"], "invalid_params")

    def test_personal_matches_and_scan_decline_capped_import_before_writing(self):
        source = self.library.rename(self.genomi_home / "custom.vcf.gz")
        db = self.genomi_home / "capped.sqlite"
        import_clinvar_vcf(source, db, max_records=1)
        for operation in ("clinvar.match_variants", "clinvar.scan_candidates"):
            with self.subTest(operation=operation):
                output = self.genomi_home / (operation + ".json")
                result = self.tool(operation, db=str(db), output=str(output))
                self.assertEqual(result["status"], "source_unavailable")
                self.assertEqual(result["reason"], "incomplete_clinvar_release")
                self.assertEqual(result["library"], "clinvar-grch38")
                self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
                self.assertFalse(output.exists())

        import_clinvar_vcf(source, db, force=True)
        for operation in ("clinvar.match_variants", "clinvar.scan_candidates"):
            with self.subTest(recovered=operation):
                result = self.tool(operation, db=str(db))
                self.assertEqual(result["evidence_envelope"]["finding_state"], "evidence_present")

    def test_incomplete_local_rows_cannot_be_reused_as_a_verified_release(self):
        source = self.library.rename(self.genomi_home / "local.vcf.gz")
        db = self.genomi_home / "manual.sqlite"
        import_clinvar_vcf(source, db)
        query = {"db": str(db), "variation_ids": ["1001"]}
        self.assertEqual(self.tool(QUERY, **query)["page"]["total"], 1)
        with connect_sqlite(db) as connection:
            connection.execute("delete from clinvar_variants where clinvar_id = '1001'")
            connection.commit()
        for operation in (QUERY, "clinvar.match_variants", "clinvar.scan_candidates"):
            with self.subTest(operation=operation):
                result = self.tool(operation, **(query if operation == QUERY else {"db": str(db)}))
                self.assertEqual(result["status"], "source_unavailable")
                self.assertEqual(result["reason"], "incomplete_clinvar_release")
        with self.assertRaisesRegex(RuntimeError, "force"):
            import_clinvar_vcf(source, db)
        import_clinvar_vcf(source, db, force=True)
        self.assertEqual(self.tool(QUERY, **query)["page"]["total"], 1)

    def test_capped_reference_blocks_both_present_and_omitted_records_until_reimport(self):
        source = self.library.rename(self.genomi_home / "local.vcf.gz")
        db = self.genomi_home / "custom.sqlite"
        import_clinvar_vcf(source, db, max_records=1)
        for variation_id in ("1001", "1057"):
            with self.subTest(variation_id=variation_id):
                output = self.genomi_home / "not-assessed.jsonl"
                blocked = self.tool(QUERY, db=str(db), variation_ids=[variation_id], output=str(output))
                self.assertFalse(output.exists())
                self.assertEqual(blocked["status"], "source_unavailable")
                self.assertEqual(blocked["reason"], "incomplete_clinvar_release")
                self.assertEqual(blocked["library"], "clinvar-grch38")
                envelope = blocked["evidence_envelope"]
                self.assertEqual(envelope["operation"], QUERY)
                self.assertEqual(envelope["finding_state"], "not_assessed")
                self.assertEqual(envelope["answer_readiness"], "cannot_answer_yet")
                self.assertFalse(envelope["negative_inference"]["allowed"])

        import_clinvar_vcf(source, db, force=True)
        result = self.tool(QUERY, db=str(db), variation_ids=["1001", "1057"])
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual([row["clinvar"]["clinvar_id"] for row in result["match_records"]], ["1001", "1057"])

    def test_uncapped_local_import_allows_empty_scope_with_or_without_limit_metadata(self):
        source = self.library.rename(self.genomi_home / "local.vcf.gz")
        db = self.genomi_home / "custom.sqlite"
        import_clinvar_vcf(source, db)
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                if legacy:
                    with connect_sqlite(db) as connection:
                        connection.execute("delete from metadata where key = 'clinvar_max_records'")
                empty = self.tool(QUERY, db=str(db), variation_ids=["1058"])
                self.assertEqual(empty["coverage_state"], "in_scope_empty")
                self.assertEqual(empty["page"]["total"], 0)
                envelope = empty["evidence_envelope"]
                self.assertEqual(envelope["coverage"]["matched_rows"], 57)
                self.assertEqual(envelope["finding_state"], "not_observed_in_consulted_scope")
                self.assertFalse(envelope["negative_inference"]["allowed"])

    def test_missing_release_is_distinct_from_a_consulted_empty_scope(self):
        self.library.unlink()
        missing = self.tool(QUERY, genes=["demo"])
        self.assertEqual(missing["status"], "requires_library_install")
        self.assertEqual(missing["operation"], QUERY)
        self.assertFalse(missing["evidence_envelope"]["negative_inference"]["allowed"])
