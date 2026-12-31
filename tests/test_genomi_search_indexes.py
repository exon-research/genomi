import sqlite3
from contextlib import closing, contextmanager
from unittest.mock import patch

from genomi.operations import OperationError, call_operation
from genomi.retrieval import hybrid, index
from genomi.runtime import context as runtime_context

from tests.support.runtime.genomi import GenomiRuntimeTestCase


class SearchIndexesTests(GenomiRuntimeTestCase):
    def _approve_metadata(self) -> None:
        sample = self.genomi_home.parent / "sample.vcf"
        sample.write_text("##fileformat=VCFv4.2\n", encoding="utf-8")
        runtime_context.set_active_agi_from_source(
            sample, status="parsed", agi_path=sample.with_suffix(".sqlite"), genome_build="GRCh38",
        )
        runtime_context.approve_agi_access(reason="Synthetic metadata test")

    def test_private_catalog_requires_current_approval_at_delivery(self) -> None:
        self._approve_metadata()
        params = {"query": "GRCh38", "include_private_metadata": True}
        search = index.IndexSnapshot.search

        def revoke_after_read(snapshot, **kwargs):
            result = search(snapshot, **kwargs)
            runtime_context.revoke_agi_access()
            return result

        with patch.object(index.IndexSnapshot, "search", revoke_after_read):
            with self.assertRaises(OperationError) as error:
                call_operation("genomi.search_indexes", params)
        self.assertEqual(error.exception.code, "active_genome_index_approval_required")
        runtime_context.approve_agi_access(reason="Restore synthetic metadata access")
        page, = call_operation("genomi.search_indexes", params)["search_results"]
        self.assertEqual(page["hits"][0]["metadata"]["genome_build"], "GRCh38")

    def test_private_catalog_belongs_to_the_approved_revision(self) -> None:
        self._approve_metadata()
        active = runtime_context.active_agi_record()
        open_index = index.open_index

        def replace_on_open(path):
            index.refresh_index(
                path, source="active_genome_index_metadata", scope="private_active_genome_index_metadata",
                field_weights={"title": 1},
                documents=[hybrid.RetrievalDocument("other", {"title": "GRCh38"}, {})],
                provenance={"active_agi_id": active["agi_id"], "agi_snapshot_id": "another-revision"},
            )
            return open_index(path)

        params = {"query": "GRCh38", "include_private_metadata": True}
        with patch.object(index, "open_index", replace_on_open):
            with self.assertRaises(OperationError) as error:
                call_operation("genomi.search_indexes", params)
        self.assertEqual(error.exception.code, "active_genome_index_snapshot_changed")
        page, = call_operation("genomi.search_indexes", params)["search_results"]
        self.assertEqual(page["hits"][0]["doc_id"], active["agi_id"])

    def test_late_metadata_writer_cannot_replace_the_current_status_for_one_revision(self) -> None:
        self._approve_metadata()
        active = runtime_context.active_agi_record()
        publish = index.refresh_index
        previous = {}

        def capture(path, **kwargs):
            previous.update(kwargs)
            return publish(path, **kwargs)

        params = {"query": "GRCh38", "include_private_metadata": True}
        with patch.object(index, "refresh_index", capture):
            call_operation("genomi.search_indexes", params)
        runtime_context.save_agi_to_registry({**active, "status": "available"})

        def finish_earlier_write(path, **kwargs):
            current = publish(path, **kwargs)
            if previous:
                publish(path, **previous)
                previous.clear()
            return current

        with patch.object(index, "refresh_index", finish_earlier_write):
            page, = call_operation("genomi.search_indexes", params)["search_results"]
        self.assertEqual(page["hits"][0]["metadata"]["status"], "available")

    def test_catalog_identity_and_hits_share_the_same_published_revision(self) -> None:
        path = index.public_index_path("part")

        def publish(source):
            index.refresh_index(
                path, source=source, scope="public", field_weights={"title": 1},
                documents=[hybrid.RetrievalDocument(source, {"title": "pine"}, {"source": source})],
            )

        publish("forest")
        open_index = index.open_index

        @contextmanager
        def publish_while_reading(path):
            with open_index(path) as snapshot:
                publish("nursery")
                yield snapshot

        params = {"source": "forest", "query": "pine", "semantic_context": {"host_expansions": ["pine"]}}
        with patch.object(index, "open_index", publish_while_reading):
            result = call_operation("genomi.search_indexes", params)
        page, = result["search_results"]
        hit, = page["hits"]
        term, = result["semantic_context"]["term_matches"]
        record, = term["matched_records"]
        self.assertEqual((page["source"], hit["metadata"], record["doc_id"]), ("forest", {"source": "forest"}, "forest"))
        current = call_operation("genomi.search_indexes", {**params, "source": "nursery"})
        self.assertEqual(current["search_results"][0]["hits"][0]["doc_id"], "nursery")

    def test_source_filter_uses_catalog_identity_and_all_current_rows(self) -> None:
        for filename in ("part1", "part2"):
            path = index.public_index_path(filename)
            index.refresh_index(
                path, source="forest", scope="public", field_weights={"title": 1},
                documents=[
                    hybrid.RetrievalDocument("first", {"title": "pine"}, {}),
                    hybrid.RetrievalDocument(filename, {"title": "maple"}, {}),
                ],
            )
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute("update retrieval_metadata set value_json='1' where key='document_count'")
        result = call_operation("genomi.search_indexes", {
            "source": "forest", "query": "pine", "limit": 1,
            "semantic_context": {"raw_query": "pine", "host_expansions": ["maple"]},
        })
        self.assertEqual([page["retrieval"]["matched_count"] for page in result["search_results"]], [2, 2])
        term, = result["semantic_context"]["term_matches"]
        self.assertEqual([record["doc_id"] for record in term["matched_records"]], ["part1", "part2"])

    def test_failed_first_publication_does_not_block_other_catalogs(self) -> None:
        doc = hybrid.RetrievalDocument("one", {"title": "forest"}, {"name": "forest"})

        def publish(source, documents):
            index.refresh_index(
                index.public_index_path(source), source=source, documents=documents,
                field_weights={"title": 1.0}, scope="public",
            )

        publish("current", [doc])
        with self.assertRaises(sqlite3.IntegrityError):
            publish("pending", [doc, doc])
        result = call_operation("genomi.search_indexes", {"query": "forest"})
        page, = result["search_results"]
        self.assertEqual((page["source"], page["hits"][0]["metadata"]), ("current", {"name": "forest"}))
        publish("pending", [doc])
        result = call_operation("genomi.search_indexes", {"query": "forest"})
        self.assertEqual([page["source"] for page in result["search_results"]], ["current", "pending"])

    def test_each_term_samples_five_records_in_fused_order_across_indexes(self) -> None:
        for source, labels in (
            ("catalog", ["cholesterol LDL"] + ["lipids"] * 5 + ["LDL lipids survey"]),
            ("empty", []),
            ("other", ["sleep"]),
            ("registry", ["LDL"] * 5),
        ):
            index.refresh_index(
                index.public_index_path(source),
                source=source,
                documents=[
                    hybrid.RetrievalDocument(str(i), {"trait": label}, {"label": label})
                    for i, label in enumerate(labels, start=1)
                ],
                field_weights={"trait": 1.0},
                scope="public",
            )

        result = call_operation("genomi.search_indexes", {
            "limit": 1,
            "semantic_context": {
                "raw_query": "cholesterol",
                "host_expansions": ["lipids"],
                "host_entities": [{"text": "LDL", "type": "phenotype"}],
            },
        })
        pages = result["search_results"]
        self.assertEqual(
            [(page["source"], page["retrieval"]["matched_count"]) for page in pages],
            [("catalog", 7), ("empty", 0), ("other", 0), ("registry", 5)],
        )
        self.assertEqual(
            [[(hit["doc_id"], hit["metadata"]["label"]) for hit in page["hits"]] for page in pages],
            [[("1", "cholesterol LDL")], [], [], [("1", "LDL")]],
        )
        # Catalog record 7 ranks sixth for lipids alone. Its LDL match puts it first among lipid samples.
        self.assertEqual(
            [
                (term["text"], [(row["source"], row["doc_id"]) for row in term["matched_records"]])
                for term in result["semantic_context"]["term_matches"]
            ],
            [
                ("lipids", [("catalog", "7"), ("catalog", "2"), ("catalog", "3"), ("catalog", "4"), ("catalog", "5")]),
                ("LDL", [("catalog", "1"), ("catalog", "7"), ("registry", "1"), ("registry", "2"), ("registry", "3")]),
            ],
        )
