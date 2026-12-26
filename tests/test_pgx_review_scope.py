"""Offline medication reviews across public, standalone, and approved stores."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import Mock, patch

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.capabilities.pharmacogenomics import clinpgx, pgx_star, pgxdb
from genomi.capabilities.pharmacogenomics.review import review_medication_interaction
from genomi.capabilities.research.intent_research import query_reviewed_research, record_reviewed_research
from genomi.capabilities.variant import variant_lookup
from genomi.evidence.store.connection import _upsert_metadata, connect_evidence
from genomi.interfaces.presentation import present_result
from genomi.operations import OperationError, call_operation
from genomi.operations.registry import handlers_pgx
from genomi.runtime import context

from tests.support.capabilities.pgx_review import PGxMedicationReviewTestBase


def _invoke(**params: object) -> dict:
    return call_operation("genomi.invoke", {
        "tool": "pharmacogenomics.review_medication",
        "params": {"drug": "examplemed", **params},
    })


def _note(
    db: Path, title: str, *, scope: str = "shared", owner: str | None = None, sample_call: bool = False,
    accessed_at: str | None = None,
) -> None:
    sample_call = sample_call or scope == "private"
    record_reviewed_research(
        db,
        {
            "target": {"type": "drug", "drug": "examplemed"},
            "source": {
                "title": title,
                "url": f"https://example.invalid/{title}",
                "accessed_at": accessed_at,
                "type": "sample_pharmacogenomic_call" if sample_call else "guideline",
                "artifact_metadata": {"db": str(db), "raw": ["discard"] * 100},
            },
            "finding": {
                "type": "pharmcat_sample_pgx_phenotype" if sample_call else "clinpgx_guideline_annotation",
                "text": f"Synthetic {title} excerpt",
            },
        },
        scope=scope,
        research_agi_id=owner,
        sync_shared=False,
    )


def _titles(result: dict) -> set[str]:
    return {row["source"]["title"] for row in result["public_evidence"]["stored_research"]["records"]}


class MedicationReviewScopeTests(PGxMedicationReviewTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.root = Path(os.environ["GENOMI_HOME"])
        self.db = self.root / "notes.sqlite"
        self.enterContext(patch.object(clinpgx, "lookup_clinpgx", return_value={"source": {"source_id": "clinpgx"}}))
        self.enterContext(patch.object(pgxdb, "lookup_pgxdb", return_value={"source": {"source_id": "pgxdb"}}))

    def _select_genome(self) -> str:
        source = self.root / "synthetic.vcf"
        source.write_text(
            "##fileformat=VCFv4.2\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            "1\t12345\trs12345\tA\tG\t.\tPASS\t.\tGT\t0/1\n",
            encoding="utf-8",
        )
        agi_path = self.root / "synthetic-index.sqlite"
        create_active_genome_index(source, agi_path, genome_build="GRCh37")
        context.assign_user_genome(
            nickname="Synthetic", source=source, agi_path=agi_path, db=self.db, genome_build="GRCh37",
        )
        return context.active_agi_record()["agi_id"]

    def test_opt_out_overrides_selected_genome_database_and_known_indexes(self) -> None:
        owner = self._select_genome()
        _note(self.db, "personal", scope="private", owner=owner)
        _note(self.db, "public")
        with (
            patch.object(handlers_pgx, "open_agi") as open_agi,
            patch.object(handlers_pgx, "_pgx_ancestry_context_provider") as ancestry,
            patch.object(variant_lookup, "lookup_variant") as lookup,
            patch.object(pgx_star, "call_star_alleles") as stars,
        ):
            result = _invoke(
                db=str(self.db), gene="CYP2C19", rsid="rs12345",
                include_active_genome_index=False, include_known_active_genome_indexes=True,
            )
        open_agi.assert_not_called()
        ancestry.assert_not_called()
        lookup.assert_not_called()
        stars.assert_not_called()
        self.assertEqual(_titles(result), {"public"})
        self.assertEqual(result["query"]["genome_build"], "GRCh38")
        defaults = {item["parameter"]: item.get("value") for item in result["defaults_applied"]}
        self.assertEqual(defaults["genome_build"], "GRCh38")
        self.assertFalse(result["sample_evidence"]["sample_context_requested"])
        self.assertFalse(result["evidence_envelope"]["personal_context"]["uses_personal_dna"])

    def test_standalone_store_needs_no_genome_for_public_notes(self) -> None:
        _note(self.db, "unassigned", scope="private")
        _note(self.db, "public")
        result = _invoke(db=str(self.db))
        self.assertEqual(_titles(result), {"public"})
        self.assertFalse(result["sample_evidence"]["sample_context_requested"])

    def test_shared_sample_example_is_context_without_personal_evidence(self) -> None:
        self._select_genome()
        _note(self.db, "example", sample_call=True)
        _note(self.db, "public")
        for active in (False, True):
            with self.subTest(active=active):
                result = _invoke(db=str(self.db), include_active_genome_index=active)
                self.assertEqual(_titles(result), {"example", "public"})
                self.assertEqual(result["sample_evidence"]["stored_sample_evidence_count"], 0)
                self.assertEqual(result["sample_evidence"]["sample_context_requested"], active)
                self.assertEqual(result["evidence_matrix"]["role_counts"], {"medication_source_evidence": 1})
                self.assertEqual(result["answer_support"]["stored_sample_pgx_summaries"], [])

    def test_review_prioritizes_evidence_before_each_target_limit(self) -> None:
        owner = self._select_genome()
        _note(self.db, "source", accessed_at="2000-01-01")
        _note(self.db, "owned", scope="private", owner=owner, accessed_at="2001-01-01")
        _note(self.db, "other", scope="private", owner="other-profile", accessed_at="2020-01-01")
        for index in range(10):
            _note(self.db, f"example-{index}", sample_call=True, accessed_at=f"201{index}-01-01")

        for active in (False, True):
            with self.subTest(active=active):
                result = _invoke(db=str(self.db), include_active_genome_index=active, limit=25)
                records = result["public_evidence"]["stored_research"]["records"]
                expected = ["owned", "source"] if active else ["source"]
                self.assertEqual([row["source"]["title"] for row in records[:len(expected)]], expected)
                self.assertEqual(records[len(expected)]["source"]["title"], "example-9")
                self.assertEqual(result["public_evidence"]["stored_source_evidence_count"], 1)
                self.assertEqual(result["sample_evidence"]["stored_sample_evidence_count"], int(active))

        ordinary = query_reviewed_research(self.db, "drug", drug="examplemed", scope="shared", limit=1)
        self.assertEqual([row["source"]["title"] for row in ordinary["records"]], ["example-9"])

    def test_limit_does_not_turn_unread_records_into_absent_public_evidence(self) -> None:
        owner = self._select_genome()
        _note(self.db, "guideline", accessed_at="2016-03-01")
        _note(self.db, "personal", scope="private", owner=owner, accessed_at="2019-02-01")
        _note(self.db, "other", scope="private", owner="other", accessed_at="2023-01-01")
        _note(self.db, "unassigned", scope="private", accessed_at="2024-01-01")

        limited = _invoke(limit=1)
        self.assertEqual(_titles(limited), {"personal"})
        self.assertEqual(limited["public_evidence"]["source_evidence_count"], 0)
        self.assertEqual(limited["sample_evidence"]["stored_sample_evidence_count"], 1)
        self.assertEqual(limited["status"], "stored_research_incomplete")
        self.assertEqual(limited["public_evidence"]["stored_research"]["status"], "limit_reached")
        self.assertEqual(limited["evidence_components"]["answer_basis"]["public_evidence"], "unresolved")
        self.assertTrue(limited["evidence_envelope"]["coverage"]["stored_research_limit_reached"])
        published = present_result("pharmacogenomics.review_medication", limited)
        self.assertEqual(published["status"], limited["status"])
        self.assertEqual(published["public_evidence"]["source_availability"]["stored_research_status"], "limit_reached")
        self.assertTrue(published["evidence_envelope"]["coverage"]["stored_research_limit_reached"])

        # The other two rows cannot influence either coverage state.
        for active, expected in ((False, {"guideline"}), (True, {"guideline", "personal"})):
            with self.subTest(active=active):
                exact = _invoke(db=str(self.db), include_active_genome_index=active, limit=len(expected))
                self.assertEqual(_titles(exact), expected)
                self.assertEqual(exact["status"], "completed")
                self.assertEqual(exact["public_evidence"]["stored_research"]["status"], "completed")
                self.assertEqual(exact["public_evidence"]["source_evidence_count"], 1)
                self.assertNotIn("stored_research_limit_reached", exact["evidence_envelope"]["coverage"])

    def test_failed_store_read_is_distinct_from_empty_or_limited_research(self) -> None:
        _note(self.db, "missing_on_failure")
        with patch(
            "genomi.capabilities.research.intent_research.query_reviewed_research",
            side_effect=OSError("reader offline"),
        ):
            failed = _invoke(db=str(self.db), include_active_genome_index=False)
        self.assertEqual(failed["status"], "stored_research_incomplete")
        self.assertEqual(failed["public_evidence"]["stored_research"]["status"], "query_failed")
        self.assertEqual(failed["public_evidence"]["source_evidence_count"], 0)
        self.assertEqual(failed["evidence_components"]["answer_basis"]["public_evidence"], "unresolved")
        self.assertTrue(failed["evidence_envelope"]["coverage"]["stored_research_query_failed"])
        self.assertNotIn("stored_research_limit_reached", failed["evidence_envelope"]["coverage"])

    def test_more_than_ten_public_sources_are_available_within_the_requested_budget(self) -> None:
        names = {f"source-{i:02d}" for i in range(14)}
        for name in sorted(names):
            _note(self.db, name)
        for size in (6, 11, 14, 25):
            with self.subTest(size=size):
                result = _invoke(db=str(self.db), limit=size, include_active_genome_index=False)
                stored = result["public_evidence"]["stored_research"]
                self.assertEqual(len(_titles(result)), min(size, len(names)))
                self.assertLessEqual(_titles(result), names)
                self.assertEqual(stored["status"], "limit_reached" if size < len(names) else "completed")
                self.assertEqual(result["public_evidence"]["source_evidence_count"], min(size, len(names)))
                self.assertEqual(result["status"], "completed")

    def test_a_copy_in_the_linked_store_does_not_consume_the_last_slot(self) -> None:
        self._select_genome()
        shared = self.root / "shared.sqlite"
        for db in (self.db, shared):
            _note(db, "same", accessed_at="2023-03-01")
        _note(shared, "older", accessed_at="2005-01-01")
        for size in (1, 2):
            with self.subTest(size=size):
                result = _invoke(db=str(self.db), shared_db=str(shared), limit=size)
                stored = result["public_evidence"]["stored_research"]
                self.assertEqual(_titles(result), {"same"} if size == 1 else {"same", "older"})
                self.assertEqual(stored["status"], "limit_reached" if size == 1 else "completed")
                self.assertEqual(stored["record_count"], size)

    def test_review_prioritizes_evidence_across_stores_before_final_limit(self) -> None:
        owner = self._select_genome()
        _note(self.db, "example", sample_call=True)
        _note(self.db, "owned", scope="private", owner=owner)
        shared = self.root / "public.sqlite"
        _note(shared, "source")
        for active, expected in ((False, {"source"}), (True, {"source", "owned"})):
            with self.subTest(active=active):
                result = _invoke(
                    db=str(self.db), shared_db=str(shared), include_active_genome_index=active, limit=len(expected),
                )
                self.assertEqual(_titles(result), expected)
                self.assertEqual(result["public_evidence"]["stored_research"]["record_count"], len(expected))

    def test_mcp_joins_only_the_approved_owner_at_the_registered_path(self) -> None:
        owner = self._select_genome()
        standalone = self.root / "standalone.sqlite"
        for db in (self.db, standalone):
            _note(db, "unassigned", scope="private")
            _note(db, "other", scope="private", owner="another-profile")
            _note(db, "selected", scope="private", owner=owner)
            _note(db, "public")
        selected = _invoke(rsid="rs12345")
        self.assertEqual(_titles(selected), {"selected", "public"})
        self.assertEqual(selected["sample_evidence"]["stored_sample_evidence_count"], 1)
        self.assertEqual(selected["sample_evidence"]["sample_match_count"], 1)
        self.assertEqual(selected["query"]["genome_build"], "GRCh37")
        for options in ({}, {"include_active_genome_index": True}):
            with self.subTest(options=options):
                result = _invoke(db=str(standalone), rsid="rs12345", **options)
                self.assertEqual(_titles(result), {"public"})
                self.assertEqual(result["sample_evidence"]["stored_sample_evidence_count"], 0)
                self.assertEqual(result["sample_evidence"]["sample_match_count"], 1)
        context.revoke_agi_access()
        with self.assertRaises(OperationError) as denied:
            _invoke(include_active_genome_index=True)
        self.assertEqual(denied.exception.code, "active_genome_index_approval_required")

    def test_python_distinguishes_omission_from_opt_out_with_supplied_facts(self) -> None:
        _note(self.db, "unassigned", scope="private")
        _note(self.db, "public")
        default = review_medication_interaction(drug="examplemed", db=self.db)
        self.assertEqual(_titles(default), {"unassigned", "public"})
        ancestry = Mock()
        with (
            patch.object(variant_lookup, "lookup_variant") as lookup,
            patch.object(pgx_star, "call_star_alleles") as stars,
        ):
            result = review_medication_interaction(
                drug="examplemed", gene="CYP2C19", rsid="rs12345", db=self.db,
                include_active_genome_index=False, has_active_genome_index_context=True,
                include_known_active_genome_indexes=True, ancestry_context_provider=ancestry,
                known_phenotype="supplied",
            )
        lookup.assert_not_called()
        stars.assert_not_called()
        ancestry.assert_not_called()
        self.assertEqual(_titles(result), {"public"})
        self.assertEqual(result["sample_evidence"]["known_sample_pgx_evidence_count"], 1)
        self.assertFalse(result["sample_evidence"]["active_genome_index_context_available"])

    def test_linked_citations_count_once_and_each_presented_id_resolves(self) -> None:
        owner = self._select_genome()
        _note(self.db, "local", scope="private", owner=owner)
        shared = self.root / "shared.sqlite"
        _note(shared, "one")
        _note(shared, "two")
        with connect_evidence(self.db, attach_shared=False) as connection:
            _upsert_metadata(connection, "shared_evidence_db", str(shared))
        result = _invoke(db=str(self.db), shared_db=str(shared))
        self.assertEqual(result["public_evidence"]["stored_source_evidence_count"], 2)
        self.assertEqual(result["public_evidence"]["stored_research"]["record_count"], 3)
        self.assertEqual(result["evidence_envelope"]["observations"]["source_evidence_count"], 2)
        matrix = present_result("genomi.invoke", result)["medication_review_matrix"]
        self.assertEqual(matrix["row_count"], 3)
        citations = matrix["stored_research_sources"]
        self.assertEqual(len(citations), 3)
        for row in matrix["rows"]:
            evidence_id, = row["stored_research_evidence_ids"]
            title = row["recommendation_text"].split()[1]
            self.assertEqual(citations[evidence_id], {
                "title": title,
                "url": f"https://example.invalid/{title}",
                "type": "sample_pharmacogenomic_call" if title == "local" else "guideline",
                "store": "private" if title == "local" else "shared",
            })
