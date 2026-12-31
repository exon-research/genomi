"""Population counts must support the frequencies returned from gnomAD and its cache."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from genomi.capabilities.clinvar.static_annotation import fetch_static_population
from genomi.evidence import query_population_frequency
from genomi.evidence.store.clinvar_records import stored_global_population_frequencies
from genomi.evidence.store.gnomad_cache import GnomadLookup
from genomi.operations import call_operation
from genomi.runtime.sqlite_support import connect_sqlite
from tests.support.capabilities.external_layers import EvidenceImportTestBase


LOCUS = {"chrom": "4", "pos": 310, "ref": "T", "alt": "G"}


def response(**groups):
    return {"data": {"variant": {**LOCUS, **groups}}}


class GnomadFrequencyCountsTests(EvidenceImportTestBase):
    def setUp(self):
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(folder) / "population.sqlite"
        self.post = self.enterContext(patch("genomi.evidence._post_graphql"))

    def fetch(self, *, force=False, **groups):
        self.post.return_value = response(**groups)
        return fetch_static_population(self.db, **LOCUS, sync_shared=False, force=force)

    def test_contradictions_in_either_panel_or_a_population_are_source_failures(self):
        for data in (
            {"ac": 500, "an": 1000, "af": 1e-6},
            {"ac": 1, "an": 1000, "homozygote_count": 90},
            {"ac": 3, "an": 1000, "homozygote_count": 2},
            {"ac": None, "an": 3, "homozygote_count": 2},
            {"ac": None, "an": 1000, "af": 0.01, "homozygote_count": 6},
            {"ac": 0, "an": 1000, "af": 1e-12},
            {"ac": 1, "an": 1000000, "af": 0},
            {"ac": 1, "an": None, "af": 0},
            {"ac": 1, "an": None, "af": 0.4},
            {"ac": 1, "an": None, "af": 5e-324},
            {"ac": None, "an": None, "af": 1e-21},
            {"ac": None, "an": None, "af": 1.5e-19, "homozygote_count": 1},
            {"ac": None, "an": None, "homozygote_count": 2**62},
            {"ac": 0, "an": 0, "af": 0},
            {"ac": 0, "an": 0, "af": 0.02},
            {"ac": 1, "an": 2**63},
        ):
            for groups in (
                {"exome": data},
                {"genome": {"ac": 4, "an": 1000, "populations": [{"id": "nfe", **data}]}},
            ):
                with self.subTest(groups=groups):
                    result = self.fetch(force=True, **groups)
                    self.assertEqual(result["status"], "source_unavailable")
                    self.assertIsNone(result["found"])
                    self.assertEqual(result["inserted_rows"], 0)
                    self.assertEqual(result["populations"], [])
        self.assertEqual(query_population_frequency(self.db, **LOCUS)["count"], 0)
        self.assertEqual(self.fetch(exome={"ac": 2, "an": 4})["status"], "completed")

    def test_preserves_reported_precision_and_derives_only_supported_frequencies(self):
        exome = {
            "ac": 100, "an": 300, "af": 0.3333333432674408, "homozygote_count": 50,
            "populations": [
                {"id": "afr", "ac": 2, "an": 5, "homozygote_count": 1},
                {"id": "amr", "ac": 0, "an": 0, "af": None},
                {"id": "eas", "ac": 0, "an": 12, "af": 0},
                {"id": "fin", "ac": None, "an": None, "af": 0.03},
                {"id": "nfe", "ac": 1, "an": None},
            ],
        }
        genome = {"ac": 1, "an": 1000000, "af": 9.999999974752427e-7}
        for status in ("completed", "cached"):
            result = self.fetch(exome=exome, genome=genome)
            self.assertEqual(result["status"], status)
            self.assertEqual(
                [(row["population"], row["allele_frequency"]) for row in result["populations"]],
                [("global", exome["af"]), ("afr", 0.4), ("amr", None), ("eas", 0),
                 ("fin", 0.03), ("nfe", None), ("global", genome["af"])],
            )
        self.post.assert_called_once()

    def test_frequency_at_the_count_limit_keeps_both_missing_counts_unknown(self):
        for hom in (0, 1):
            frequency = (1 + hom) / (2**63 - 1)
            result = self.fetch(force=True, exome={"ac": None, "an": None, "af": frequency, "homozygote_count": hom})
            row, = result["populations"]
            self.assertEqual((row["allele_count"], row["allele_number"], row["allele_frequency"]), (None, None, frequency))

    def test_missing_denominator_stays_unknown_and_requires_a_possible_frequency(self):
        reported = 0.3333333432674408
        self.fetch(exome={"ac": 1, "an": None, "af": reported})
        row, = self.fetch()["populations"]
        self.assertEqual((row["allele_count"], row["allele_number"], row["allele_frequency"]), (1, None, reported))
        with connect_sqlite(self.db) as conn:
            conn.execute("update population_frequencies set allele_frequency = 0.4")
            conn.commit()
        self.assertEqual(query_population_frequency(self.db, **LOCUS)["count"], 0)

    def test_invalid_refresh_preserves_the_verified_cache(self):
        saved = self.fetch(exome={"ac": 2, "an": 10})
        result = self.fetch(exome={"ac": 2, "an": 10, "af": 0.9}, force=True)
        self.assertEqual(result["status"], "source_unavailable")
        cached = self.fetch()
        self.assertEqual(cached["status"], "cached")
        self.assertEqual(cached["populations"], saved["populations"])

    def test_matching_digest_does_not_validate_a_contradictory_frequency(self):
        groups = {"exome": {"ac": 500, "an": 1000}}
        self.fetch(**groups)
        data = query_population_frequency(self.db, **LOCUS)
        data["records"][0]["allele_frequency"] = 1e-6
        with connect_sqlite(self.db) as conn:
            conn.execute("update population_frequencies set allele_frequency = 1e-6")
            conn.execute(
                "update metadata set value = json_set(value, '$.records_digest', ?) where key like 'gnomad_fetch:%'",
                (GnomadLookup.digest(data),),
            )
            conn.commit()
        self.assertEqual(query_population_frequency(self.db, **LOCUS)["count"], 0)
        repaired = self.fetch(**groups)
        self.assertEqual(repaired["status"], "completed")
        self.assertEqual(repaired["populations"][0]["allele_frequency"], 0.5)

    def test_inconsistent_cached_rows_are_filtered_before_limits_and_trigger_refetch(self):
        groups = {"exome": {"ac": 1, "an": 10}, "genome": {"ac": 3, "an": 100}}
        self.fetch(**groups)
        with connect_sqlite(self.db) as conn:
            conn.execute("update population_frequencies set homozygote_count = 1 where source = 'gnomad_r4_exome'")
            # A cache without a digest must meet the same count constraints.
            row = conn.execute("select key, value from metadata where key like 'gnomad_fetch:%'").fetchone()
            metadata = json.loads(row["value"])
            metadata.pop("records_digest")
            conn.execute("update metadata set value = ? where key = ?", (json.dumps(metadata), row["key"]))
            conn.commit()

        allele = ("4", 310, "T", "G")
        resolved = call_operation("variant.resolve", {
            **LOCUS, "db": str(self.db), "shared_db": str(self.db), "include_active_genome_index": False,
        })
        for rows in (
            query_population_frequency(self.db, **LOCUS, limit=1)["records"],
            stored_global_population_frequencies(self.db, [allele], genome_build="GRCh38")[allele],
            resolved["public_context"]["population_frequencies"],
        ):
            self.assertEqual([(r["source"], r["allele_frequency"]) for r in rows], [("gnomad_r4_genome", 0.03)])
        self.assertEqual(self.fetch(**groups)["status"], "completed")
        self.assertEqual(self.fetch(**groups)["status"], "cached")
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(query_population_frequency(self.db, **LOCUS)["count"], 2)
