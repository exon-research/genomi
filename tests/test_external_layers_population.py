from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from genomi.capabilities.clinvar.static_annotation import (
    fetch_static_population,
)
from genomi.evidence import (
    _gnomad_population_batch,
    init_evidence_db,
    query_population_frequency,
)
from genomi.evidence.store.population import ancestry_group_frequencies
from genomi.operations import call_operation
from genomi.runtime.sqlite_support import connect_sqlite
from tests.support.capabilities.external_layers import (
    EvidenceImportTestBase,
)


class PopulationFrequencyTests(EvidenceImportTestBase):
    def test_population_request_and_reported_defaults_use_the_same_assembly(self):
        with tempfile.TemporaryDirectory() as tmp:
            params = {
                "chrom": "1", "pos": 50, "ref": "C", "alt": "T",
                "db": str(Path(tmp) / "panel.sqlite"), "sync_shared": False,
            }
            for assembly, dataset, incompatible in (
                ("GRCh37", "gnomad_r2_1", "gnomad_r4"),
                ("GRCh38", "gnomad_r4", "gnomad_r2_1"),
            ):
                query = {**params, "genome_build": assembly}
                with patch("genomi.evidence._post_graphql", return_value={"data": {"variant": None}}) as post:
                    result = call_operation("gnomad.fetch_population_frequency", query)
                    self.assertEqual(post.call_args.args[1]["variables"]["dataset"], dataset)
                    self.assertEqual(result["dataset"], dataset)
                    defaults = {row["parameter"]: row["value"] for row in result["defaults_applied"]}
                    self.assertEqual(defaults["dataset"], dataset)
                    with self.assertRaisesRegex(ValueError, "requires"):
                        call_operation("gnomad.fetch_population_frequency", {**query, "dataset": incompatible})
                    self.assertEqual(post.call_count, 1)

    def test_incompatible_cached_api_rows_do_not_hide_valid_file_evidence(self):
        locus = {"chrom": "1", "pos": 50, "ref": "C", "alt": "T"}
        data = {"data": {"variant": {**locus, "exome": {"ac": 2, "an": 10}, "genome": None}}}
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "panel.sqlite"
            with patch("genomi.evidence._post_graphql", return_value=data):
                fetch_static_population(db, **locus, genome_build="GRCh38", sync_shared=False)
            with connect_sqlite(db) as conn:
                conn.execute("update population_frequencies set genome_build='GRCh37'")
                conn.commit()
            self.assertEqual(query_population_frequency(db, **locus, genome_build="GRCh37")["count"], 0)
            result = call_operation("variant.resolve", {
                "db": str(db), "shared_db": str(db), **locus, "genome_build": "GRCh37", "include_active_genome_index": False,
            })
            self.assertNotIn("gnomad_r4_exome", json.dumps(result))
            # A locally projected VCF may legitimately share the source name.
            with connect_sqlite(db) as conn:
                conn.execute("update population_frequencies set raw_info_json='{}'")
                conn.commit()
            self.assertEqual(query_population_frequency(db, **locus, genome_build="GRCh37")["count"], 1)

    def test_public_fetch_does_not_mix_dataset_or_endpoint_even_on_cached_absence(self):
        locus = {"chrom": "2", "pos": 70, "ref": "G", "alt": "C"}
        data = {"data": {"variant": {**locus, "exome": {"ac": 1, "an": 200}, "genome": None}}}
        operation = "gnomad.fetch_population_frequency"
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "panel.sqlite"
            params = {"db": str(db), "sync_shared": False, **locus}
            with patch("genomi.evidence._post_graphql", return_value=data):
                call_operation(operation, {**params, "dataset": "gnomad_r3"})
                call_operation(operation, {**params, "api_url": "https://fixture.test/other"})
            with patch("genomi.evidence._post_graphql", return_value={"data": {"variant": None}}) as post:
                for status in ("completed", "cached"):
                    result = call_operation(operation, params)
                    self.assertEqual(result["status"], status)
                    self.assertFalse(result["found"])
                    self.assertEqual(result["summary"]["record_count"], 0)
                    self.assertEqual(result["populations"], [])
                    self.assertEqual(result["evidence_envelope"]["finding_state"], "not_observed_in_consulted_scope")
                self.assertEqual(post.call_count, 1)
            broad = query_population_frequency(db, **locus)
            self.assertEqual([r["source"] for r in broad["records"]], ["gnomad_r3_exome"])

    def test_invalid_responses_never_create_a_negative_or_replace_verified_data(self):
        locus = {"chrom": "2", "pos": 71, "ref": "G", "alt": "C"}
        variant = {**locus, "exome": {"ac": 1, "an": 200}, "genome": None}
        valid = {"data": {"variant": variant}}
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "panel.sqlite"
            params = {**locus, "sync_shared": False}
            for response in (
                {}, {"data": None}, {"data": {}}, {"data": {"variant": {**variant, "pos": 72}}},
                {"data": {"variant": {**variant, "variant_id": "2-72-G-C"}}},
                {"data": {"variant": {**variant, "exome": {"ac": 5, "an": 1}}}},
                {"data": {"variant": {**variant, "genome": {"ac": 1, "an": 5, "af": float("nan")}}}},
            ):
                with patch("genomi.evidence._post_graphql", return_value=response) as post:
                    rejected = fetch_static_population(db, **params)
                    self.assertEqual(rejected["status"], "source_unavailable")
                    self.assertIsNone(rejected["found"])
                    post.assert_called_once()
            self.assertEqual(query_population_frequency(db, **{**locus, "pos": 72})["count"], 0)
            with patch("genomi.evidence._post_graphql", return_value=valid):
                saved = fetch_static_population(db, **params)
            with patch("genomi.evidence._post_graphql", return_value={}):
                self.assertEqual(fetch_static_population(db, **params, force=True)["status"], "source_unavailable")
            with patch("genomi.evidence._post_graphql", side_effect=AssertionError("cached")):
                cached = fetch_static_population(db, **params)
                self.assertEqual(cached["populations"], saved["populations"])

    def test_allele_spellings_share_one_entry_and_reject_invalid_requests_before_io(self):
        locus = {"chrom": "2", "pos": 70, "ref": "G", "alt": "C"}
        data = {"data": {"variant": {**locus, "exome": {"ac": 1, "an": 200}, "genome": None}}}
        operation = "gnomad.fetch_population_frequency"
        with tempfile.TemporaryDirectory() as tmp:
            params = {**locus, "db": str(Path(tmp) / "panel.sqlite"), "sync_shared": False, "genome_build": "GRCh37"}
            with patch("genomi.evidence._post_graphql", return_value=data) as post:
                for invalid in ({"pos": 0}, {"pos": -1}, {"alt": "g"}, {"dataset": "Gnomad_r4"}):
                    with self.assertRaises(ValueError):
                        call_operation(operation, {**params, **invalid})
                post.assert_not_called()
                result = call_operation(operation, {**params, "chrom": "chr2", "alt": "c", "genome_build": "hg19"})
                cached = call_operation(operation, params)
                self.assertEqual(cached["status"], "cached")
                self.assertEqual(cached["genome_build"], "GRCh37")
                self.assertEqual(cached["populations"], result["populations"])
                post.assert_called_once()

    def test_emitted_frequency_request_satisfies_the_original_spelling_without_crossing_builds(self):
        locus = {"chrom": "2", "pos": 70, "ref": "G", "alt": "C"}
        data = {"data": {"variant": {**locus, "exome": {"ac": 1, "an": 200}, "genome": None}}}
        with tempfile.TemporaryDirectory() as tmp:
            for alias, canonical, other in (("hg19", "GRCh37", "GRCh38"), ("hg38", "GRCh38", "GRCh37")):
                params = {
                    "chrom": "chr2", "pos": 70, "ref": "g", "alt": "c", "genome_build": alias,
                    "db": str(Path(tmp) / f"{alias}.sqlite"), "include_active_genome_index": False,
                }
                operation = "variant.gather_allele_context"
                first = call_operation(operation, params)
                action = next(a for a in first["evidence_options"] if a.get("component") == "public_population_frequency")
                self.assertEqual(action["target"]["genome_build"], canonical)
                with patch("genomi.evidence._post_graphql", return_value=data):
                    call_operation(action["available_operation"], {**action["target"], "db": params["db"], "sync_shared": False})
                for build, expected in ((alias, 1), (canonical, 1), (other, 0), ("isolated", 0)):
                    query = {**params, "genome_build": build}
                    gathered = call_operation(operation, query)
                    resolved = call_operation("variant.resolve", query)
                    self.assertEqual(gathered["public_population_compare"]["count"], expected)
                    self.assertEqual(len(resolved["public_context"]["population_frequencies"]), expected)
                    if expected:
                        self.assertFalse(any(a["component"] == "public_population_frequency" for a in gathered["evidence_options"]))

    def test_complete_wide_panel_and_repair_of_in_place_cache_damage(self):
        locus = {"chrom": "1", "pos": 44, "ref": "A", "alt": "G"}
        groups = [{"id": f"panel:{i}", "ac": 0, "an": 100} for i in range(503)]
        variant = {**locus, "exome": {"ac": 1, "an": 50, "populations": groups}, "genome": {"ac": 3, "an": 300}}
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "panel.sqlite"
            with patch("genomi.evidence._post_graphql", return_value={"data": {"variant": variant}}) as post:
                for attempt in range(3):
                    result = fetch_static_population(db, **locus, sync_shared=False)
                    self.assertEqual(result["summary"]["record_count"], 505)
                    self.assertEqual([r["allele_frequency"] for r in result["populations"]], [0.02, 0.01])
                    self.assertEqual(post.call_count, attempt + 1)
                    with connect_sqlite(db) as conn:
                        if attempt == 0:
                            conn.execute("update population_frequencies set allele_frequency=0 where population='global'")
                        elif attempt == 1:
                            conn.execute("delete from population_frequencies where population='global'")
                        conn.commit()
                self.assertEqual(fetch_static_population(db, **locus, sync_shared=False)["status"], "cached")
                self.assertEqual(post.call_count, 3)

    def test_gnomad_population_batch_calculates_population_af(self) -> None:
        variant = {
            "variant_id": "1-10250-A-C",
            "rsids": ["rs1"],
            "chrom": "1",
            "pos": 10250,
            "ref": "A",
            "alt": "C",
            "exome": {
                "ac": 10,
                "an": 100,
                "af": 0.1,
                "homozygote_count": 1,
                "populations": [
                    {"id": "nfe", "ac": 2, "an": 50, "homozygote_count": 0},
                ],
            },
            "genome": None,
        }

        batch = _gnomad_population_batch(
            variant,
            dataset="gnomad_r4",
            genome_build="GRCh38",
            api_url="https://example.test/api",
            imported_at="2026-01-01T00:00:00+00:00",
        )

        self.assertEqual(len(batch), 2)
        self.assertEqual(batch[0][5], "gnomad_r4_exome")
        self.assertEqual(batch[0][7], "global")
        self.assertEqual(batch[0][10], 0.1)
        self.assertEqual(batch[1][7], "nfe")
        self.assertEqual(batch[1][10], 0.04)

    def test_frequency_table_lists_ancestry_groups_and_counts_the_finer_splits(self) -> None:
        def record(source: str, population: str, frequency: float) -> dict[str, object]:
            return {
                "source": source,
                "source_version": "gnomad_r4",
                "population": population,
                "allele_frequency": frequency,
                "allele_count": 1,
                "allele_number": 10,
                "homozygote_count": 0,
                "imported_at": "2026-01-01T00:00:00+00:00",
            }

        table = ancestry_group_frequencies(
            {
                "records": [
                    record("gnomad_r4_exome", "global", 0.15),
                    record("gnomad_r4_exome", "XX", 0.15),
                    record("gnomad_r4_exome", "eas", 0.09),
                    record("gnomad_r4_exome", "eas_XY", 0.09),
                    record("gnomad_r4_genome", "global", 0.16),
                    record("gnomad_r4_genome", "1kg:jpt", 0.1),
                    record("gnomad_r4_genome", "hgdp:bedouin_XX", 0.06),
                ]
            }
        )

        self.assertEqual(
            [(row["source"], row["population"], row["allele_frequency"]) for row in table["populations"]],
            [("gnomad_r4_exome", "global", 0.15), ("gnomad_r4_exome", "eas", 0.09), ("gnomad_r4_genome", "global", 0.16)],
        )
        self.assertEqual(table["rows_in_evidence_storage"], {"sex_split": 3, "reference_subpopulation": 1})

    def test_fetch_population_writes_directly_to_shared_for_linked_run_db(self) -> None:
        variant = {
            "variant_id": "1-10250-A-C",
            "rsids": ["rs1"],
            "chrom": "1",
            "pos": 10250,
            "ref": "A",
            "alt": "C",
            "exome": {
                "ac": 10,
                "an": 100,
                "af": 0.1,
                "homozygote_count": 1,
                "populations": [
                    {"id": "nfe", "ac": 2, "an": 50, "homozygote_count": 0},
                ],
            },
            "genome": None,
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_db = tmp_path / "run.sqlite"
            shared_db = tmp_path / "shared.sqlite"
            init_evidence_db(run_db)
            with connect_sqlite(run_db) as connection:
                for key in ("source_evidence_db", "shared_evidence_db"):
                    connection.execute(
                        """
                        insert into metadata(key, value) values(?, ?)
                        on conflict(key) do update set value = excluded.value
                        """,
                        (key, json.dumps(str(shared_db))),
                    )
                connection.commit()

            with patch("genomi.evidence._post_graphql", return_value={"data": {"variant": variant}}):
                result = fetch_static_population(
                    run_db,
                    "1",
                    10250,
                    "A",
                    "C",
                    shared_evidence_db=shared_db,
                    sync_shared=True,
                )

            self.assertEqual(result["public_write_db"], str(shared_db))
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["summary"]["record_count"], 2)
            self.assertEqual(result["shared_sync"]["status"], "direct_shared_write")
            with connect_sqlite(run_db) as connection:
                local_rows = connection.execute("select count(*) from population_frequencies").fetchone()[0]
            with connect_sqlite(shared_db) as connection:
                shared_rows = connection.execute("select count(*) from population_frequencies").fetchone()[0]
            self.assertEqual(local_rows, 0)
            self.assertEqual(shared_rows, 2)
            visible = query_population_frequency(run_db, "1", 10250, "A", "C")
            self.assertEqual(visible["count"], 2)

    def test_population_fetch_operation_envelope_tracks_records(self) -> None:
        variant = {
            "variant_id": "1-10250-A-C",
            "rsids": ["rs1"],
            "chrom": "1",
            "pos": 10250,
            "ref": "A",
            "alt": "C",
            "exome": {
                "ac": 10,
                "an": 100,
                "af": 0.1,
                "homozygote_count": 1,
                "populations": [
                    {"id": "nfe", "ac": 2, "an": 50, "homozygote_count": 0},
                ],
            },
            "genome": None,
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_db = tmp_path / "run.sqlite"
            shared_db = tmp_path / "shared.sqlite"
            init_evidence_db(run_db)

            with patch("genomi.evidence._post_graphql", return_value={"data": {"variant": variant}}) as post:
                fetched = call_operation(
                    "gnomad.fetch_population_frequency",
                    {
                        "db": str(run_db),
                        "shared_db": str(shared_db),
                        "chrom": "1",
                        "pos": 10250,
                        "ref": "A",
                        "alt": "C",
                    },
                )

            self.assertEqual(fetched["status"], "completed")
            self.assertEqual(fetched["summary"]["record_count"], 2)
            self.assertEqual([row["population"] for row in fetched["populations"]], ["global", "nfe"])
            self.assertEqual(fetched["evidence_envelope"]["finding_state"], "evidence_present")
            self.assertEqual(post.call_count, 1)

            with patch("genomi.evidence._post_graphql", side_effect=AssertionError("cached fetch should not call gnomAD")):
                cached = call_operation(
                    "gnomad.fetch_population_frequency",
                    {
                        "db": str(run_db),
                        "shared_db": str(shared_db),
                        "chrom": "1",
                        "pos": 10250,
                        "ref": "A",
                        "alt": "C",
                    },
                )

            self.assertEqual(cached["status"], "cached")
            self.assertEqual(cached["summary"]["record_count"], 2)
            self.assertEqual(cached["evidence_envelope"]["finding_state"], "evidence_present")

    def test_population_fetch_operation_envelope_tracks_empty_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_db = tmp_path / "run.sqlite"
            shared_db = tmp_path / "shared.sqlite"
            init_evidence_db(run_db)

            with patch("genomi.evidence._post_graphql", return_value={"data": {"variant": None}}):
                result = call_operation(
                    "gnomad.fetch_population_frequency",
                    {
                        "db": str(run_db),
                        "shared_db": str(shared_db),
                        "chrom": "1",
                        "pos": 10250,
                        "ref": "A",
                        "alt": "C",
                    },
                )

            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["summary"]["record_count"], 0)
            self.assertFalse(result["found"])
            self.assertEqual(result["populations"], [])
            self.assertEqual(result["evidence_envelope"]["finding_state"], "not_observed_in_consulted_scope")

    def test_fetch_population_returns_structured_status_when_gnomad_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_db = tmp_path / "run.sqlite"
            shared_db = tmp_path / "shared.sqlite"
            init_evidence_db(run_db)

            with patch("genomi.evidence._post_graphql", side_effect=RuntimeError("gnomAD API request failed: offline")):
                result = fetch_static_population(
                    run_db,
                    "1",
                    10250,
                    "A",
                    "C",
                    shared_evidence_db=shared_db,
                    sync_shared=True,
                )

            self.assertEqual(result["status"], "source_unavailable")
            self.assertEqual(result["summary"]["record_count"], 0)
            self.assertEqual(result["inserted_rows"], 0)
            self.assertEqual(result["populations"], [])
            self.assertIn("offline", result["error"])
            self.assertEqual(result["shared_sync"]["status"], "direct_shared_write")

    def test_population_fetch_operation_envelope_tracks_source_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_db = tmp_path / "run.sqlite"
            shared_db = tmp_path / "shared.sqlite"
            init_evidence_db(run_db)

            with patch("genomi.evidence._post_graphql", side_effect=RuntimeError("gnomAD API request failed: offline")):
                result = call_operation(
                    "gnomad.fetch_population_frequency",
                    {
                        "db": str(run_db),
                        "shared_db": str(shared_db),
                        "chrom": "1",
                        "pos": 10250,
                        "ref": "A",
                        "alt": "C",
                    },
                )

            self.assertEqual(result["status"], "source_unavailable")
            self.assertEqual(result["summary"]["record_count"], 0)
            self.assertEqual(result["populations"], [])
            self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")


if __name__ == "__main__":
    unittest.main()
