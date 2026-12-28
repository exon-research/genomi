"""Revisit linked ClinVar releases through the session and table APIs."""

import gzip
import json
import os
from pathlib import Path
from unittest.mock import patch

from genomi import GenomeTables
from genomi.evidence.store import clinvar_history, clinvar_match
from genomi.evidence.store.clinvar_files import match_manifest
from genomi.operations import call_operation
from genomi.runtime import background_jobs, context
from genomi.runtime.libraries import manager
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

QUERY = "clinvar.query_matches"
MATCH = "clinvar.match_variants"
HEADER = "##fileformat=VCFv4.2\n##reference=GRCh38\n"
COLUMNS = "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO"


class ClinVarHistoryTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        self.library.parent.mkdir(parents=True)
        self.sample = self.genomi_home / "sample.vcf"
        self.sample.write_text(
            HEADER + COLUMNS + "\tFORMAT\tSAMPLE\n"
            "1\t100\t.\tA\tC,G\t60\tPASS\t.\tGT:FT\t0/2:PASS\n"
            "1\t150\t.\tA\tG\t60\tPASS\t.\tGT:FT\t0/1:LowDP\n"
            "1\t200\t.\tAC\tAT\t60\tPASS\t.\tGT\t0/1\n"
        )
        self.tool("genomi.parse_source", source=str(self.sample), genome_build="GRCh38")
        self.run_record = context.active_accessible_agi_record()
        self.matches = Path(self.run_record["matches"])
        self.previous = self.matches.with_name(f".{self.matches.name}.previous")
        self.select("A")
        join = "_write_clinvar_active_genome_index_direct_matches"
        self.join = self.enterContext(patch.object(clinvar_match, join, wraps=getattr(clinvar_match, join)))

    def select(self, tag):
        # Identical file dates and counts. Only the compressed release bytes distinguish the records.
        source = self.genomi_home / f"{tag}.vcf.gz"
        if not source.exists():
            with gzip.open(source, "wt") as stream:
                stream.write(HEADER + "##fileDate=20260312\n##source=ClinVar\n" + COLUMNS + "\n")
                for number in range(100, 127):
                    stream.write(
                        f"1\t100\t{number}\tA\tC,G\t.\t.\tCLNSIG=Benign;GENEINFO=DEMO:1;RS={number};TAG={tag}\n"
                    )
                stream.write("1\t150\t150\tA\tG\t.\t.\tGENEINFO=DEMO:1\n")
                stream.write("1\t201\t201\tC\tT\t.\t.\tGENEINFO=PAD:2\n")
        self.library.unlink(missing_ok=True)
        self.library.symlink_to(source)

    def test_revisit_reuses_complete_rows_and_reapplies_selection_and_approval(self):
        first = self.tool(QUERY, info_fields=["TAG"])
        self.assertEqual(first["page"]["total"], 27)
        (action,) = first["evidence_envelope"]["next_actions"]
        original = match_manifest(self.matches)
        original_bytes = self.matches.read_bytes()
        self.select("B")
        second = self.tool(QUERY, info_fields=["TAG"])
        self.assertEqual(second["match_records"][0]["clinvar"]["info"], {"TAG": "B"})
        self.assertNotEqual(first["clinvar_release"]["source_sha256"], second["clinvar_release"]["source_sha256"])
        self.assertEqual(self.tool(QUERY, error=True, **action["params"])["error"], "invalid_params")
        self.assertEqual(self.previous.read_bytes(), original_bytes)
        self.assertEqual(self.previous.stat().st_mode & 0o777, 0o600)
        self.select("A")
        with patch.dict(os.environ, GENOMI_SESSION_ID="unapproved"):
            denied = self.tool(QUERY, agi_id=self.run_record["agi_id"], error=True)
            self.assertEqual(denied["error"], "active_genome_index_approval_required")
            self.assertEqual(self.previous.read_bytes(), original_bytes)
        with GenomeTables() as genome:
            selected = genome.query_matches(rsids=["rs112"], info_fields=["TAG"])
            self.assertEqual(selected.result["clinvar_release"], first["clinvar_release"])
            (row,) = selected
            self.assertEqual(row["clinvar"]["info"], {"TAG": "A"})
            self.assertEqual(row["sample_call"]["alt"], "G")
            self.assertEqual(list(genome.match_calls(selected, fields=["FT"]))[0]["format_FT"], "PASS")
            self.assertEqual(len(genome.query_matches(variation_ids=["150"])), 0)
        self.assertEqual(match_manifest(self.matches), original)
        self.assertEqual(self.matches.read_bytes(), original_bytes)
        self.assertEqual(self.tool(QUERY, **action["params"])["page"]["emitted"], 2)
        self.select("B")
        self.assertEqual(self.tool(QUERY, info_fields=["TAG"])["match_records"], second["match_records"])
        self.assertEqual(self.join.call_count, 2)
        removed = self.tool("active_genome_index.remove", agi_id=self.run_record["agi_id"], confirmed_by_user=True)
        self.assertTrue(removed["artifacts_removed"])
        self.assertFalse(self.previous.exists())
        self.assertTrue(self.sample.exists())
        self.assertTrue(self.library.is_file())

    def test_only_one_previous_release_and_force_bypasses_it(self):
        for release, status in [
            ("A", "completed"), ("B", "completed"), ("C", "completed"),
            ("B", "cached"), ("A", "completed"),
        ]:
            with self.subTest(release=release):
                self.select(release)
                self.assertEqual(self.tool(MATCH)["status"], status)
        self.select("B")
        self.assertEqual(self.tool(MATCH, force=True)["status"], "completed")
        self.assertEqual(self.join.call_count, 5)

    def test_trimmed_and_exact_generations_replay_independently(self):
        for release in ("A", "B", "A"):
            self.select(release)
            exact = self.tool(QUERY, genes=["PAD"])
            self.assertEqual(exact["coverage_state"], "in_scope_empty")
            trimmed = self.tool(QUERY, genes=["PAD"], include_trimmed_sample_alleles=True)
            self.assertEqual(trimmed["match_records"][0]["match_basis"], "trimmed_sample_allele")
            self.assertEqual(trimmed["clinvar_release"], exact["clinvar_release"])
        self.assertEqual(self.join.call_count, 4)

    def test_stale_bytes_same_size_and_mtime_trigger_a_fresh_join(self):
        self.tool(MATCH)
        original = self.matches.read_bytes()
        self.select("B")
        self.tool(MATCH)
        info = self.previous.stat()
        self.previous.write_bytes(original.replace(b"Benign", b"Edited"))
        os.utime(self.previous, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.select("A")
        self.assertEqual(self.tool(MATCH)["status"], "completed")
        self.assertEqual(self.matches.read_bytes(), original)
        self.assertEqual(self.join.call_count, 3)

    def test_rebuilt_index_does_not_reuse_earlier_import_timestamp(self):
        self.tool(MATCH)
        release, timestamp = self.release_time()
        self.select("B")
        self.tool(MATCH)
        manager.clinvar_index_path("GRCh38", release).unlink()
        self.select("A")
        self.assertEqual(self.tool(MATCH)["status"], "completed")
        new_release, new_time = self.release_time()
        self.assertEqual(new_release, release)
        self.assertNotEqual(new_time, timestamp)

    def release_time(self):
        manifest = match_manifest(self.matches)
        row = json.loads(self.matches.read_bytes().splitlines()[0])
        return manifest["clinvar_evidence"]["source_sha256"], row["clinvar"]["imported_at"]

    def test_size_limit_and_custom_exports_do_not_retain_streams(self):
        destination = self.genomi_home / "exports" / self.matches.name
        with patch.object(clinvar_history, "_MAX_BYTES", 1):
            for release in ("A", "B", "A"):
                self.select(release)
                self.assertEqual(self.tool(MATCH)["status"], "completed")
        self.assertFalse(self.previous.exists())
        for release in ("A", "B", "A"):
            self.select(release)
            self.assertEqual(self.tool(MATCH, output=str(destination))["status"], "completed")
        self.assertCountEqual(list(destination.parent.iterdir()), [destination, Path(f"{destination}.genomi-manifest.json")])

    def test_unrelated_files_or_links_are_never_replaced(self):
        for target in (self.sample, self.previous):
            with self.subTest(target=target):
                if target == self.sample:
                    self.previous.symlink_to(target)
                else:
                    self.previous.unlink()
                    self.previous.write_text("unrelated")
                original = target.read_bytes()
                for release in ("A", "B", "A"):
                    self.select(release)
                    self.tool(MATCH)
                self.assertEqual(self.previous.read_bytes(), original)
                self.assertEqual(self.previous.is_symlink(), target == self.sample)

    def test_worker_replay_and_current_materialization_have_distinct_authority(self):
        check = "genomi.check_background_job"
        params = {"info_fields": ["TAG"]}
        with patch.dict(os.environ, GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS="30"):
            job = background_jobs.start_operation_job(QUERY, params)
            original = self.tool(check, job_id=job["job_id"])["operation_result"]
        self.assertEqual(original["match_records"][0]["clinvar"]["info"], {"TAG": "A"})
        self.select("B")
        current = self.tool(QUERY, **params)
        self.assertEqual(current["match_records"][0]["clinvar"]["info"], {"TAG": "B"})
        replay = self.tool(check, job_id=job["job_id"])["operation_result"]
        self.assertEqual(replay, original)
        self.assertEqual(match_manifest(self.matches)["clinvar_evidence"]["source_sha256"],
                         current["clinvar_release"]["source_sha256"])
        self.select("A")
        self.assertEqual(self.tool(QUERY, **params)["match_records"], original["match_records"])
        self.assertEqual(self.join.call_count, 1)  # Only B needed an in-process join.
        context.revoke_agi_access()
        self.assertEqual(self.tool(QUERY, error=True)["error"], "active_genome_index_approval_required")
        self.assertEqual(self.tool(check, error=True, job_id=job["job_id"])["error"], "background_job_context_changed")

    def test_failure_to_join_preserves_both_generations(self):
        self.tool(MATCH)
        self.select("B")
        self.tool(MATCH)
        before = match_manifest(self.matches), self.matches.read_bytes(), self.previous.read_bytes()
        self.select("C")
        self.join.side_effect = OSError("interrupted")
        with self.assertRaises(OSError):
            call_operation(MATCH, {})
        self.assertEqual((match_manifest(self.matches), self.matches.read_bytes(), self.previous.read_bytes()), before)
        self.join.side_effect = None
        self.select("A")
        self.assertEqual(self.tool(MATCH)["status"], "cached")

    def test_unsupported_links_fall_back_to_regular_matching(self):
        self.tool(MATCH)
        self.select("B")
        with patch.object(clinvar_history.os, "link", side_effect=OSError("unsupported")):
            self.assertEqual(self.tool(MATCH)["status"], "completed")
        self.assertEqual(self.tool(MATCH)["status"], "cached")
        self.select("A")
        self.assertEqual(self.tool(MATCH)["status"], "completed")

    def test_mismatched_canonical_bytes_prevent_replay(self):
        self.tool(MATCH)
        original = self.matches.read_bytes()
        self.select("B")
        self.tool(MATCH)
        self.matches.write_bytes(b"partial")
        self.select("A")
        self.assertEqual(self.tool(MATCH)["status"], "completed")
        self.assertEqual(self.matches.read_bytes(), original)

    def test_failed_stream_publication_keeps_both_previous_releases(self):
        self.tool(MATCH)
        self.select("B")
        self.tool(MATCH)
        self.select("C")
        replace = os.replace

        def interrupt(source, target):
            if Path(target) == self.matches:
                raise OSError("publication failed")
            return replace(source, target)

        with patch.object(os, "replace", side_effect=interrupt), self.assertRaisesRegex(OSError, "publication failed"):
            call_operation(MATCH, {})
        for tag in ("B", "A"):
            self.select(tag)
            self.assertEqual(self.tool(MATCH)["status"], "cached")
            row = self.tool(QUERY, info_fields=["TAG"])["match_records"][0]
            self.assertEqual(row["clinvar"]["info"], {"TAG": tag})

    def test_changed_retained_manifest_cannot_supply_statistics(self):
        self.tool(MATCH)
        self.select("B")
        self.tool(MATCH)
        manifest_path = Path(f"{self.matches}.genomi-manifest.json")
        manifest = json.loads(manifest_path.read_bytes())
        manifest["previous_matches"]["manifest"]["stats"]["skipped_non_pass_records"] = 0
        manifest_path.write_text(json.dumps(manifest))
        self.select("A")
        result = self.tool(MATCH)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["stats"]["skipped_non_pass_records"], 1)

    def test_custom_store_cannot_reuse_another_stores_private_generation(self):
        self.tool(MATCH)
        self.select("B")
        self.tool(MATCH)
        self.select("A")
        custom = self.genomi_home / "another.sqlite"
        self.assertEqual(self.tool(MATCH, db=str(custom))["status"], "completed")
        self.assertEqual(match_manifest(self.matches)["evidence_db"], str(custom))
        self.assertEqual(self.join.call_count, 3)

    def test_replay_requires_both_original_liftover_chains(self):
        from genomi.runtime.liftover import chain_file_path, get_liftover

        def install_chain(source, target, shift):
            chain = chain_file_path(source, target)
            chain.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(chain, "wt") as stream:
                stream.write(f"chain 10 chr1 1000 + 0 400 chr1 1000 + {shift} {shift + 400} 1\n400\n\n")

        sample = self.genomi_home / "hg19.vcf"
        sample.write_text(self.sample.read_text().replace("GRCh38", "GRCh37"))
        self.tool("genomi.parse_source", source=str(sample), genome_build="GRCh37")
        install_chain("GRCh37", "GRCh38", 0)
        install_chain("GRCh38", "GRCh37", 0)
        get_liftover.cache_clear()
        self.addCleanup(get_liftover.cache_clear)
        for tag in ("A", "B", "A"):
            self.select(tag)
            result = self.tool(QUERY, info_fields=["TAG"])
            self.assertEqual(result["match_records"][0]["clinvar"]["info"], {"TAG": tag})
            self.assertEqual(result["match_records"][0]["liftover"]["source_build"], "GRCh37")
        self.assertEqual(self.join.call_count, 2)
        install_chain("GRCh38", "GRCh37", 1)
        self.select("B")
        self.assertEqual(self.tool(QUERY)["coverage_state"], "in_scope_empty")
        self.assertEqual(self.join.call_count, 3)
