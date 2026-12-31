"""Public score search with installed, unreadable and missing catalog files."""

import os
from pathlib import Path

from genomi.operations import call_operation
from genomi.runtime.libraries import manager
from genomi.runtime.sqlite_support import connect_sqlite
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase


class CatalogSearchTests(PolygenicScoreTestBase):
    def setUp(self) -> None:
        super().setUp()
        library = manager.status("pgs-catalog-score-metadata")
        self.catalog = Path(library["required_paths"][0])
        self.catalog.parent.mkdir(parents=True, exist_ok=True)
        self.header = "Polygenic Score (PGS) ID,Reported Trait,Mapped Trait(s) (EFO ID),License/Terms of Use\n"

    def test_changed_catalog_refreshes_scores_and_public_index_even_with_same_size_and_mtime(self) -> None:
        self.catalog.write_text(self.header + "PGS900001,alpha,EFO_1,terms A\n")
        stamp = self.catalog.stat()
        initial = call_operation("prs.search_scores", {"query": "alpha"})
        self.assertEqual(initial["results"][0]["license_terms"], "terms A")

        self.catalog.write_text(self.header + "PGS900001,alpha,EFO_1,terms B\n")
        os.utime(self.catalog, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        changed_terms = call_operation("prs.search_scores", {"query": "alpha"})
        self.assertEqual(changed_terms["results"][0]["license_terms"], "terms B")

        self.catalog.write_text(self.header + "PGS900001,delta,EFO_2,terms B\n")
        os.utime(self.catalog, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        current = call_operation("prs.search_scores", {"query": "delta", "efo_id": "EFO:2"})
        self.assertEqual(current["results"][0]["license_terms"], "terms B")
        public = call_operation("genomi.search_indexes", {"source": "pgs_scores", "query": "delta"})
        self.assertEqual(public["search_results"][0]["hits"][0]["metadata"]["Reported Trait"], "delta")

    def test_unreadable_catalog_uses_whole_index_for_scope_and_filtered_evidence(self) -> None:
        self.catalog.write_text(
            self.header
            + "PGS900001,alpha,EFO_1,terms A\n"
            + "PGS900002,beta,EFO_1,terms B\n"
            + "PGS900003,beta,EFO_2,terms C\n"
        )
        params = {
            "query": "alpha", "efo_id": "EFO:1", "limit": 1,
            "semantic_context": {"raw_query": "alpha", "host_expansions": ["beta"]},
        }
        installed = call_operation("prs.search_scores", params)
        self.catalog.rename(self.catalog.with_suffix(".bak"))
        missing = call_operation("prs.search_scores", params)
        self.assertEqual(missing["status"], "requires_library_install")

        self.catalog.mkdir()
        cached = call_operation("prs.search_scores", params)
        self.assertEqual(cached["status"], "completed_from_cached_index")
        self.assertEqual(cached["source"]["row_count_consulted"], 3)
        self.assertEqual(cached["retrieval"]["candidate_count"], 2)
        self.assertEqual(cached["summary"], {"matched_count": 2, "returned_count": 1})
        self.assertEqual(cached["results"][0]["pgs_id"], "PGS900001")
        self.assertEqual(cached["semantic_context"]["term_matches"][0]["matched_record_ids"], ["PGS900002"])
        for key in ("results", "retrieval", "semantic_context"):
            self.assertEqual(cached[key], installed[key])

        no_hits = call_operation("prs.search_scores", {"efo_id": "EFO:3"})
        self.assertEqual(no_hits["status"], "completed_from_cached_index")
        self.assertEqual(no_hits["source"]["row_count_consulted"], 3)
        self.assertEqual(no_hits["summary"], {"matched_count": 0, "returned_count": 0})

    def test_cached_scope_counts_rows_even_if_the_recorded_total_is_stale(self) -> None:
        self.catalog.write_text(self.header + "PGS900001,alpha,EFO_1,terms A\nPGS900002,beta,EFO_2,terms B\n")
        installed = call_operation("prs.search_scores", {"query": "alpha"})
        self.catalog.rename(self.catalog.with_suffix(".bak"))
        self.catalog.mkdir()
        for total in ("0", "99"):
            with self.subTest(total=total):
                with connect_sqlite(installed["retrieval"]["index_path"]) as db:
                    db.execute("update retrieval_metadata set value_json=? where key='document_count'", (total,))
                cached = call_operation("prs.search_scores", {"efo_id": "EFO:1"})
                self.assertEqual(cached["status"], "completed_from_cached_index")
                self.assertEqual(cached["source"]["row_count_consulted"], 2)
                self.assertEqual([row["pgs_id"] for row in cached["results"]], ["PGS900001"])

    def test_empty_index_cannot_substitute_for_unreadable_catalog(self) -> None:
        self.catalog.write_text(self.header)
        empty = call_operation("prs.search_scores", {"query": "alpha"})
        self.assertEqual(empty["summary"], {"matched_count": 0, "returned_count": 0})
        self.catalog.rename(self.catalog.with_suffix(".bak"))
        self.catalog.mkdir()
        blocked = call_operation("prs.search_scores", {"query": "alpha"})
        self.assertEqual(blocked["status"], "source_unavailable")
        self.assertEqual(blocked["results"], [])

    def test_bom_catalog_preserves_quoted_fields_and_off_page_phenotype_samples(self) -> None:
        self.catalog.write_text(
            self.header
            + 'PGS900010,alpha,EFO_1,"Étude, première\r\npartie"\n\n'
            + "".join(f"PGS90000{i},beta,EFO_1,terms\n" for i in range(6)),
            encoding="utf-8-sig",
        )
        params = {
            "query": "alpha", "limit": 1,
            "semantic_context": {
                "raw_query": "alpha",
                "host_entities": [{"text": "BETA", "type": "gene"}, {"text": "beta", "type": "phenotype"}],
            },
        }
        result = call_operation("prs.search_scores", params)
        self.assertEqual(result["summary"], {"matched_count": 7, "returned_count": 1})
        score, = result["results"]
        self.assertEqual((score["pgs_id"], score["license_terms"]), ("PGS900010", "Étude, première\npartie"))
        match, = result["semantic_context"]["term_matches"]
        self.assertEqual(match["text"], "beta")
        self.assertEqual(match["matched_record_ids"], [f"PGS90000{i}" for i in range(5)])

    def test_malformed_catalog_is_unavailable_and_keeps_the_last_public_index(self) -> None:
        original = "PGS900001,alpha,EFO_1,terms A\n"
        self.catalog.write_text(self.header + original)
        call_operation("prs.search_scores", {"query": "alpha"})
        header = self.header.encode()
        row = b"PGS900002,beta,EFO_1,terms B\n"
        for problem, contents in {
            "empty file": b"",
            "missing ID column": b"Reported Trait\nbeta\n",
            "duplicate columns": header.rstrip() + b",Reported Trait\n",
            "missing ID": header + b",beta,EFO_1,terms B\n",
            "invalid ID": header + b"local,beta,EFO_1,terms B\n",
            "duplicate ID": header + row + row,
            "short row": header + b"PGS900002,beta\n",
            "long row": header + row.rstrip() + b",extra\n",
            "unclosed quote": header + b'PGS900002,beta,EFO_1,"broken',
            "invalid UTF-8": header + row + b"\xff",
        }.items():
            with self.subTest(problem=problem):
                self.catalog.write_bytes(contents)
                result = call_operation("prs.search_scores", {"query": "beta"})
                self.assertEqual(result["status"], "source_unavailable")
                self.assertEqual(result["source_status"]["error"], "invalid_catalog_score_metadata")
                self.assertEqual(result["evidence_envelope"]["answer_readiness"], "cannot_answer_yet")
                self.assertEqual(result["results"], [])
        public = call_operation("genomi.search_indexes", {"source": "pgs_scores", "query": "alpha"})
        page, = public["search_results"]
        self.assertEqual([hit["doc_id"] for hit in page["hits"]], ["PGS900001"])
