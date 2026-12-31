from __future__ import annotations

import gzip
import json
import urllib.error
from pathlib import Path
from unittest import mock

import numpy as np
import pysam

from genomi.capabilities.prs import reference_genotypes as prs_reference_genotypes
from genomi.capabilities.prs import scoring_files
from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation, list_operations
from genomi.runtime.libraries import manager as library_manager
from genomi.runtime.libraries import reference_genotypes as panel_genotypes
from genomi.runtime.libraries import tabix_range
from genomi.runtime.sqlite_support import connect_sqlite
from tests.support.capabilities import prs_reference
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase

PGS_ID = prs_reference.PGS_ID


class PolygenicScoreReferenceGenotypeTests(PolygenicScoreTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.world = prs_reference.ReferenceWorld(Path(self._home_tmp.name) / "world")
        panel = self.world.use_local_reference_panel()
        panel.start()
        self.addCleanup(panel.stop)
        scoring_file = self.world.write_scoring_file()
        self.imported = call_operation("prs.import_scoring_file", {"pgs_id": PGS_ID, "scoring_file": str(scoring_file)})

    def _cached_dosages(self) -> dict:
        return library_manager.load_prs_reference_genotypes(
            score_id=PGS_ID, genome_build="GRCh38", variant_indexes=list(range(10))
        )

    def test_import_stores_effect_allele_dosage_for_every_reference_sample(self) -> None:
        result = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["coverage_state"], "data_returned")
        summary = result["reference_genotypes"]
        self.assertEqual(summary["library"], "1000g-30x-phased-genotypes")
        self.assertEqual(summary["sample_count"], 120)
        self.assertEqual(summary["score_variant_count"], 10)
        self.assertEqual(summary["found_variant_count"], 8)
        self.assertEqual(summary["not_in_panel_variant_count"], 1)
        self.assertEqual(summary["outside_panel_scope_variant_count"], 1)
        self.assertIn("internationalgenome.org", summary["source_urls"]["igsr_collection"])
        self.assertEqual(result["next_actions"], [{"action": "repeat_original_score_calculation"}])
        self.assertEqual(result["defaults_applied"][0]["parameter"], "genome_build")

        cached = self._cached_dosages()
        self.assertEqual(cached["samples"], self.world.sample_ids)
        self.assertEqual(sorted(cached["dosages"]), list(range(8)))
        for row, (_chrom, _pos, _ref, alt, effect, _other, _weight, _freq) in enumerate(prs_reference.SCORE_VARIANTS):
            alt_counts = self.world.score_genotypes[row]
            expected = alt_counts if effect == alt else 2 - alt_counts
            np.testing.assert_array_equal(cached["dosages"][row], expected)

    def test_import_result_presents_without_local_paths(self) -> None:
        presented = present_result(
            "prs.import_reference_genotypes",
            call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID}),
        )

        self.assertEqual(presented["status"], "completed")
        self.assertEqual(presented["reference_genotypes"]["found_variant_count"], 8)
        self.assertEqual(
            {key for key in presented["reference_genotypes"] if key.endswith(("_path", "_dir", "_db"))},
            set(),
        )

    def test_repeated_import_reuses_the_cache_without_reading_the_panel(self) -> None:
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})

        with mock.patch.object(tabix_range, "read_bytes", side_effect=AssertionError("cache must be reused")):
            again = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})

        self.assertEqual(again["status"], "already_installed")
        self.assertEqual(again["reference_genotypes"]["found_variant_count"], 8)

    def test_reference_calls_must_be_diploid_for_each_sample(self):
        panel = self.world.directory / "panel.chr1.vcf"
        with gzip.open(f"{panel}.gz", "rt") as handle:
            lines = handle.read().splitlines()
        changes = {
            "100": ["1", "0|1|1"],
            "200": ["1|1|0", "1"],
            "300": ["0?1", "0/1"],
            "400": ["0/-1", "1/1"],
        }
        with panel.open("w") as handle:
            for line in lines:
                fields = line.split("\t")
                if not line.startswith("#") and fields[1] in changes:
                    fields[9:11] = changes[fields[1]]
                if not line.startswith("#") and fields[1] == "20000":
                    fields[8] = "DP"
                handle.write("\t".join(fields) + "\n")
        pysam.tabix_index(str(panel), preset="vcf", force=True)
        result = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self.assertEqual(result["reference_genotypes"]["found_variant_count"], 3)
        self.assertEqual(set(self._cached_dosages()["dosages"]), {5, 6, 7})

    def test_reference_split_rows_must_agree_and_fit_two_copies(self) -> None:
        count = len(self.world.samples)
        heterozygotes = ["1|0"] * count
        conflict = ["1|1", *heterozygotes[1:]]
        self.world.replace_panel_sites({
            100: [("C", heterozygotes), ("C", conflict)],
            200: [("T", heterozygotes), ("A", ["1", *heterozygotes[1:]])],
            400: [("T", heterozygotes), ("T", heterozygotes)],
            20000: [("A", heterozygotes), ("C", conflict)],
        })
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        doses = self._cached_dosages()["dosages"]
        self.assertEqual(set(doses), {2, 3, 5, 6, 7})
        np.testing.assert_array_equal(doses[3], np.ones(count))

    def test_reference_complement_counts_each_distinct_alternate_once(self) -> None:
        first = panel_genotypes._alt_dosages(b"1|0\t1|0\t0|0", 3, 1)
        second = panel_genotypes._alt_dosages(b"0|1\t0|0\t0|0", 3, 1)
        rows = [("G", ["T"], first), ("G", ["A"], second), ("G", ["T"], first)]
        request = panel_genotypes.VariantRequest(0, "1", 200, "G", None)
        _, _, counts = panel_genotypes._effect_dosage(request, rows)
        np.testing.assert_array_equal(counts, [0, 1, 2])
        for effect, other in ("GT", "TG"):
            paired = panel_genotypes.VariantRequest(0, "1", 200, effect, other)
            self.assertIsNone(panel_genotypes._effect_dosage(paired, rows))

    def test_panel_requires_every_genotype_to_fit_the_declared_pair(self):
        for effect, other, expected in (("T", "C", [2, 1, 0]), ("C", "T", [0, 1, 2])):
            request = panel_genotypes.VariantRequest(0, "3", 86128431, effect, other)
            for gt in (b"0/2", b"1/2", b"2/2"):
                calls = panel_genotypes._alt_dosages(b"0/0\t0/1\t1/1\t" + gt, 4, 2)
                self.assertIsNone(panel_genotypes._effect_dosage(request, [("T", ["C", "A"], calls)]))
                _, _, counts = panel_genotypes._effect_dosage(request, [("T", ["C", "A"], calls[:, :3])])
                np.testing.assert_array_equal(counts, expected)

    def test_mixed_panel_alternates_preserve_literal_genotype_indexes(self) -> None:
        count = len(self.world.samples)
        first = ["1|1", "1|0", "0|0"] * (count // 3)
        second = ["2|2", "2|0", "0|0"] * (count // 3)
        self.world.replace_panel_sites({
            100: [("<NON_REF>,C", second)],
            200: [("A", ["0|0"] * count), ("T,*", first)],
            300: [("G", first), ("<DUP>", ["1|0"] * count)],
            400: [("T", first), ("G,*", ["0|2", *first[1:]])],
            20000: [("A,<NON_REF>", ["2|1", *first[1:]])],
        })
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        doses = self._cached_dosages()["dosages"]
        self.assertEqual(set(doses), {0, 1, 2, 5, 6, 7})
        np.testing.assert_array_equal(doses[0], [2, 1, 0] * (count // 3))
        np.testing.assert_array_equal(doses[1], [0, 1, 2] * (count // 3))
        np.testing.assert_array_equal(doses[2], doses[0])

    def test_crlf_panel_preserves_sample_order_and_dosages(self):
        path = self.world.directory / "panel.chr1.vcf"
        with gzip.open(f"{path}.gz", "rb") as handle:
            path.write_bytes(handle.read().replace(b"\n", b"\r\n"))
        pysam.tabix_index(str(path), preset="vcf", force=True)
        result = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self.assertEqual(result["status"], "completed")
        cached = self._cached_dosages()
        self.assertEqual(cached["samples"], self.world.sample_ids)
        self.assertEqual(set(cached["dosages"]), set(range(8)))
        np.testing.assert_array_equal(cached["dosages"][0], self.world.score_genotypes[0])

    def test_invalid_indexed_coordinates_block_import_until_repaired(self):
        path = self.world.directory / "panel.chr1.vcf"
        with gzip.open(f"{path}.gz", "rt") as handle:
            text = handle.read()
        for invalid in (
            text.replace("chr1\t100\t", "chr1\t0100\t"),
            text.replace("chr1\t100\t", "chr1\t1_00\t"),
            text.replace("##contig=<ID=chr1>", "##contig=<ID=chr1,length=99>"),
        ):
            path.write_text(invalid)
            pysam.tabix_index(str(path), preset="vcf", force=True)
            result = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
            self.assertEqual(result["status"], "source_unavailable")
            self.assertEqual(result["progress"]["stored_variant_count"], 1)
        self.world.write_reference_panel_files()
        repaired = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self.assertEqual(repaired["status"], "completed")
        self.assertEqual(repaired["reference_genotypes"]["found_variant_count"], 8)

    def test_wrong_panel_assembly_blocks_import(self):
        path = self.world.directory / "panel.chr1.vcf"
        with gzip.open(f"{path}.gz", "rt") as handle:
            text = handle.read()
        path.write_text(text.replace("##fileformat=VCFv4.2", "##fileformat=VCFv4.2\n##reference=GRCh37"))
        pysam.tabix_index(str(path), preset="vcf", force=True)
        result = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self.assertEqual(result["status"], "source_unavailable")
        self.assertEqual(result["progress"]["stored_variant_count"], 1)

    def test_duplicate_panel_sample_labels_block_import(self) -> None:
        path = self.world.directory / "panel.chr1.vcf"
        with gzip.open(f"{path}.gz", "rt") as handle:
            text = handle.read()
        path.write_text(text.replace(self.world.sample_ids[1], self.world.sample_ids[0]))
        pysam.tabix_index(str(path), preset="vcf", force=True)
        result = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self.assertEqual(result["status"], "source_unavailable")
        self.assertIn("sample", result["source_status"]["error"])
        self.assertEqual(result["progress"]["stored_variant_count"], 1)
        self.world.write_reference_panel_files()
        self.assertEqual(call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})["status"], "completed")

    def test_unverified_reference_ploidy_requires_a_fresh_import(self):
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        manifest = panel_genotypes.cache_dir(PGS_ID, "GRCh38") / panel_genotypes.MANIFEST_NAME
        original = json.loads(manifest.read_text())
        original.pop("genotype_model", None)
        manifest.write_text(json.dumps(original))
        status = library_manager.prs_reference_genotypes_status(score_id=PGS_ID, genome_build="GRCh38")
        self.assertEqual(status["status"], "stale")
        refreshed = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self.assertEqual(refreshed["status"], "completed")
        self.assertEqual(refreshed["reference_genotypes"]["found_variant_count"], 8)

    def test_interrupted_import_reports_source_unavailable_and_resumes_from_stored_windows(self) -> None:
        real_read = tabix_range.read_window_lines
        calls: list[tuple[str, int]] = []

        def failing_on_chromosome_two(source: str, span: tabix_range.WindowRange, **kwargs: object) -> list[bytes]:
            if span.contig == "chr2":
                raise urllib.error.URLError("connection reset")
            return real_read(source, span, **kwargs)

        with (
            mock.patch.object(panel_genotypes, "FETCH_ATTEMPTS", 1),
            mock.patch.object(tabix_range, "read_window_lines", side_effect=failing_on_chromosome_two),
        ):
            interrupted = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})

        self.assertEqual(interrupted["status"], "source_unavailable")
        self.assertEqual(interrupted["progress"], {"requested_variant_count": 10, "stored_variant_count": 7})
        self.assertEqual(interrupted["next_actions"][0]["operation"], "prs.import_reference_genotypes")
        self.assertTrue(interrupted["next_actions"][0]["resumes_from_stored_progress"])
        state = library_manager.prs_reference_genotypes_status(score_id=PGS_ID, genome_build="GRCh38")
        self.assertEqual(state["status"], "incomplete")
        self.assertFalse(state["installed"])

        def recording(source: str, span: tabix_range.WindowRange, **kwargs: object) -> list[bytes]:
            calls.append((span.contig, span.window))
            return real_read(source, span, **kwargs)

        with mock.patch.object(tabix_range, "read_window_lines", side_effect=recording):
            resumed = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})

        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["reference_genotypes"]["found_variant_count"], 8)
        self.assertEqual({contig for contig, _window in calls}, {"chr2"})

    def test_interrupted_panel_rechecks_stored_dosages_before_resume(self):
        read = tabix_range.read_window_lines

        def interrupt(source, span, **kwargs):
            if span.contig == "chr2":
                raise TimeoutError
            return read(source, span, **kwargs)

        with (
            mock.patch.object(panel_genotypes, "FETCH_ATTEMPTS", 1),
            mock.patch.object(tabix_range, "read_window_lines", side_effect=interrupt),
        ):
            result = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self.assertEqual(result["status"], "source_unavailable")
        directory = panel_genotypes.cache_dir(PGS_ID, "GRCh38")
        with connect_sqlite(directory / panel_genotypes.GENOTYPES_DB_NAME) as db:
            db.execute("update variants set dosages=zeroblob(length(dosages)) where variant_index=0")
        status = library_manager.prs_reference_genotypes_status(score_id=PGS_ID, genome_build="GRCh38")
        self.assertEqual(status["status"], "stale")
        self.assertEqual(call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})["status"], "completed")
        np.testing.assert_array_equal(self._cached_dosages()["dosages"][0], self.world.score_genotypes[0])

    def test_cache_built_for_other_score_rows_is_stale(self) -> None:
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        variants = scoring_files.load_variants(self.imported["score_cache"]["score_dir"])
        current = prs_reference_genotypes.variants_digest(variants)
        changed = prs_reference_genotypes.variants_digest([{**variants[0], "effect_allele": "T"}, *variants[1:]])

        installed = library_manager.prs_reference_genotypes_status(
            score_id=PGS_ID, genome_build="GRCh38", variants_digest=current
        )
        stale = library_manager.prs_reference_genotypes_status(
            score_id=PGS_ID, genome_build="GRCh38", variants_digest=changed
        )

        self.assertTrue(installed["installed"])
        self.assertEqual(stale["status"], "stale")
        self.assertFalse(stale["installed"])
        self.assertIn("prs.import_reference_genotypes", stale["install_command"])

    def test_score_beyond_retrieval_limit_is_out_of_scope(self) -> None:
        with mock.patch.object(panel_genotypes, "VARIANT_LIMIT", 5):
            result = call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})

        self.assertEqual(result["status"], "out_of_scope_for_input")
        self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(result["score_variant_count"], 10)
        self.assertEqual(result["reference_retrieval_variant_limit"], 5)
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertEqual(envelope["guidance"], ["out_of_scope_for_input:choose_score_within_reference_retrieval_limit"])
        self.assertEqual(result["next_actions"][0]["action"], "choose_score_within_reference_retrieval_limit")

    def test_score_with_no_variant_in_panel_is_in_scope_empty(self) -> None:
        scoring_file = Path(self._home_tmp.name) / "PGS900003_hmPOS_GRCh38.txt"
        scoring_file.write_text(
            "#pgs_id=PGS900003\n"
            "hm_chr\thm_pos\trsID\teffect_allele\tother_allele\teffect_weight\n"
            "1\t150\trs90\tA\tG\t0.5\n"
            "2\t64000\trs91\tT\tC\t0.2\n",
            encoding="utf-8",
        )
        call_operation("prs.import_scoring_file", {"pgs_id": "PGS900003", "scoring_file": str(scoring_file)})

        result = call_operation("prs.import_reference_genotypes", {"pgs_id": "PGS900003"})

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["coverage_state"], "in_scope_empty")
        self.assertEqual(result["reference_genotypes"]["found_variant_count"], 0)
        self.assertEqual(result["reference_genotypes"]["not_in_panel_variant_count"], 2)

    def test_score_that_is_not_imported_asks_for_the_scoring_file_first(self) -> None:
        result = call_operation("prs.import_reference_genotypes", {"pgs_id": "PGS900777"})

        self.assertEqual(result["status"], "requires_score_import")
        self.assertEqual(result["next_actions"][0]["operation"], "prs.import_scoring_file")
        self.assertIn("ask_user", result)

    def test_operation_declares_write_scope_and_public_panel_network_source(self) -> None:
        tools = {tool["name"]: tool for tool in list_operations(capability="polygenic-score")}
        annotations = tools["prs.import_reference_genotypes"]["annotations"]

        schema = tools["prs.import_reference_genotypes"]["inputSchema"]
        self.assertEqual(set(schema["properties"]), {"pgs_id", "score_dir", "genome_build"})
        self.assertIn("pgs_id_or_score_dir", annotations["requires"])
        self.assertIn("igsr_1000_genomes_ftp", annotations["dependencyContract"]["externalNetwork"])
        self.assertEqual(annotations["operationScope"], "write")
