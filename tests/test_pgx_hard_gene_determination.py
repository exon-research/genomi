"""What a medication review says about CYP2D6 and the HLA risk alleles.

These genes decide the most serious drug reactions and are not determined by
the record classes an Active Genome Index holds. The review has to say that,
per gene, instead of reporting the gene as an ordinary observed-nothing result.
"""

from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.capabilities.pharmacogenomics import pgx_determination
from genomi.capabilities.pharmacogenomics.review import review_medication_interaction
from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation

from tests.support.capabilities.pgx_review import PGxMedicationReviewTestBase

_VCF_HEADER = (
    "##fileformat=VCFv4.2\n"
    "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
)
# rs2395029 is the HLA-B*57:01 tag; rs3892097 and rs1065852 are CYP2D6
# allele-defining positions. GRCh38 coordinates.
_TAG_CARRIER_ROWS = (
    "6\t31464003\trs2395029\tT\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:38:99\n"
    "22\t42128945\trs3892097\tC\tT\t.\tPASS\t.\tGT:DP:GQ\t0/1:41:99\n"
    "22\t42130692\trs1065852\tG\tA\t.\tPASS\t.\tGT:DP:GQ\t0/0:40:99\n"
)
# The same sites read on the opposite strand, as a consumer export can report
# them: neither curated allele appears.
_COMPLEMENT_STRAND_ROWS = "6\t31464003\trs2395029\tA\tC\t.\tPASS\t.\tGT:DP:GQ\t0/1:38:99\n"


def _clinpgx(genes: list[str]) -> dict:
    return {
        "source": {"source_id": "clinpgx"},
        "summary": {
            "guideline_annotation_count": len(genes),
            "clinical_annotation_count": 0,
            "label_annotation_count": 0,
        },
        "guideline_annotations": [
            {
                "guideline_source": "CPIC",
                "name": f"{gene} guideline annotation",
                "summary": "guideline recommendation text",
                "source_url": "https://example.invalid/guideline",
                "related_genes": [{"symbol": gene}],
            }
            for gene in genes
        ],
        "sample_follow_up_targets": {"rsids": [], "genes": [{"symbol": gene} for gene in genes]},
        "clinical_verification": {"requires_before_personal_actionability": []},
        "raw_calls": [],
        "record_research_payloads": [],
    }


_PGXDB_EMPTY = {
    "source": {"source_id": "pgxdb"},
    "summary": {"pgx_record_count": 0},
    "pgx_records": [],
    "raw_calls": [],
    "record_research_payloads": [],
}


@contextmanager
def _public_sources(genes: list[str]):
    with (
        patch("genomi.capabilities.pharmacogenomics.clinpgx.lookup_clinpgx", return_value=_clinpgx(genes)),
        patch("genomi.capabilities.pharmacogenomics.pgxdb.lookup_pgxdb", return_value=_PGXDB_EMPTY),
    ):
        yield


class HardPharmacogeneDeterminationTests(PGxMedicationReviewTestBase):
    def _select_active_genome(self, rows: str) -> None:
        """Parse a small public-fixture VCF and select it for this session."""

        tmp = tempfile.mkdtemp()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp)
        source = Path("sample.vcf")
        source.write_text(_VCF_HEADER + rows, encoding="utf-8")
        agi_path = Path("active-genome-index.sqlite")
        create_active_genome_index(source, agi_path, reuse_existing=False)
        call_operation(
            "active_genome_index.assign_user_genome",
            {
                "nickname": "Determination test",
                "source": str(source),
                "agi_path": str(agi_path),
                "genome_build": "GRCh38",
            },
        )

    def _records(self, result: dict) -> dict:
        determination = result["sample_evidence"]["pharmacogene_determination"]
        return {
            str(record.get("hla_allele") or record["gene"]): record
            for record in determination["records"]
        }

    def test_cyp2d6_review_reports_structural_alleles_as_not_determined(self) -> None:
        self._select_active_genome(_TAG_CARRIER_ROWS)
        with _public_sources(["CYP2D6"]):
            result = call_operation("pharmacogenomics.review_medication", {"drug": "codeine"})

        determination = result["sample_evidence"]["pharmacogene_determination"]
        record = self._records(result)["CYP2D6"]
        self.assertEqual(record["determination_state"], "structural_and_copy_number_alleles_not_determined")
        self.assertEqual(record["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(record["diplotype_assignment_rule"], "no_diplotype_from_active_genome_index")
        self.assertEqual(determination["undetermined_genes"], ["CYP2D6"])
        self.assertEqual(record["active_genome_index_data_types"], ["vcf"])
        allele_classes = {item["allele_class"] for item in record["not_determinable_allele_classes"]}
        self.assertEqual(
            allele_classes,
            {
                "whole_gene_deletion",
                "gene_duplication_or_multiplication",
                "cyp2d6_cyp2d7_hybrid",
                "hemizygous_zygosity_ambiguity",
                "indel_defined_star_alleles",
            },
        )
        observations = {marker["rsid"]: marker for marker in record["marker_observations"]}
        self.assertEqual(observations["rs3892097"]["observation_state"], "variant_allele_observed")
        self.assertEqual(observations["rs3892097"]["variant_allele_count"], 1)
        self.assertEqual(observations["rs3892097"]["star_alleles_with_variant_allele"], ["*4"])
        self.assertEqual(observations["rs1065852"]["observation_state"], "reference_allele_observed")
        self.assertEqual(observations["rs28371725"]["observation_state"], "not_observed_in_active_genome_index")
        self.assertIn(
            "pharmacogene_not_determined_from_this_data_type:do_not_report_the_gene_as_a_normal_result",
            result["evidence_envelope"]["guidance"],
        )
        self.assertEqual(
            result["evidence_envelope"]["observations"]["pharmacogene_determination"]["undetermined_genes"],
            ["CYP2D6"],
        )
        self.assertEqual(result["interpretation_readiness"]["undetermined_pharmacogenes"], ["CYP2D6"])
        self.assertIn(
            "CYP2D6 diplotype, copy number, or activity score from a caller that handles structural and copy number variation",
            result["interpretation_readiness"]["requires_before_personal_actionability"],
        )
        cyp2d6_rows = [row for row in result["medication_review_matrix"]["rows"] if row["gene"] == "CYP2D6"]
        self.assertTrue(cyp2d6_rows)
        for row in cyp2d6_rows:
            self.assertEqual(row["sample_relevance"]["state"], "pharmacogene_structural_alleles_not_determined")
            self.assertEqual(row["gene_determination"]["coverage_state"], "out_of_scope_for_input")

    def test_cyp2d6_specialized_outside_call_is_reported_as_determined(self) -> None:
        self._select_active_genome(_TAG_CARRIER_ROWS)
        with _public_sources(["CYP2D6"]):
            result = call_operation(
                "pharmacogenomics.review_medication",
                {
                    "drug": "codeine",
                    "gene": "CYP2D6",
                    "known_diplotype": "*1/*5",
                    "known_phenotype": "Intermediate Metabolizer",
                    "known_pgx_source": "pharmcat_sample_pgx_matrix",
                    "source_sample_pgx_row_id": "samplepgx_codeine",
                },
            )

        record = self._records(result)["CYP2D6"]
        self.assertEqual(record["determination_state"], "specialized_call_supplied")
        self.assertEqual(record["coverage_state"], "data_returned")
        self.assertEqual(record["specialized_call"]["source_id"], "pharmcat_sample_pgx_matrix")
        self.assertEqual(record["specialized_call"]["known_diplotype"], "*1/*5")
        self.assertEqual(result["sample_evidence"]["pharmacogene_determination"]["undetermined_genes"], [])
        self.assertNotIn("undetermined_pharmacogenes", result["interpretation_readiness"])

    def test_abacavir_tag_snp_is_reported_as_a_proxy_needing_hla_typing(self) -> None:
        self._select_active_genome(_TAG_CARRIER_ROWS)
        with _public_sources(["HLA-B"]):
            result = call_operation("pharmacogenomics.review_medication", {"drug": "abacavir"})

        record = self._records(result)["HLA-B*57:01"]
        self.assertEqual(record["determination_state"], "proxy_tag_variant_allele_observed")
        self.assertEqual(record["coverage_state"], "data_returned")
        self.assertEqual(record["observation"]["rsid"], "rs2395029")
        self.assertEqual(record["observation"]["variant_allele_count"], 1)
        self.assertEqual(record["confirmation_required"], ["clinical_hla_typing"])
        self.assertEqual(record["proxy_tag"]["validated_reference_populations"], ["EUR"])
        self.assertTrue(record["proxy_tag"]["stated_limits"])
        self.assertEqual(
            [source["identifier"] for source in record["sources"] if source.get("identifier")],
            ["PMID:18684101"],
        )
        self.assertEqual(
            record["population_validity"]["state"],
            "sample_reference_population_context_unavailable",
        )
        self.assertEqual(
            record["population_validity"]["sample_reference_population_context"]["operation"],
            "ancestry.estimate_population_context",
        )
        self.assertIn(
            "hla_tag_snp_proxy_only:confirm_with_clinical_hla_typing_before_use",
            result["evidence_envelope"]["guidance"],
        )
        self.assertEqual(
            result["interpretation_readiness"]["hla_alleles_with_proxy_tag_evidence_only"],
            ["HLA-B*57:01"],
        )
        hla_rows = [row for row in result["medication_review_matrix"]["rows"] if row["gene"] == "HLA-B"]
        self.assertTrue(hla_rows)
        for row in hla_rows:
            self.assertEqual(row["sample_relevance"]["state"], "hla_proxy_tag_variant_allele_observed")
            self.assertEqual(row["gene_determination"]["proxy_tag_rsids"], ["rs2395029"])

    def test_tag_outside_its_validated_population_is_out_of_scope_not_negative(self) -> None:
        self._select_active_genome(_TAG_CARRIER_ROWS)
        with _public_sources(["HLA-B"]):
            result = review_medication_interaction(
                drug="abacavir",
                include_active_genome_index=True,
                has_active_genome_index_context=True,
                ancestry_context_provider=lambda: {
                    "status": "completed",
                    "operation": "ancestry.estimate_population_context",
                    "reference_superpopulation": "AFR",
                    "marker_overlap_quality": "high",
                },
            )

        record = self._records(result)["HLA-B*57:01"]
        self.assertEqual(record["determination_state"], "proxy_tag_variant_allele_observed")
        self.assertEqual(record["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(
            record["population_validity"]["state"],
            "sample_projects_outside_validated_reference_populations",
        )
        self.assertEqual(
            record["population_validity"]["sample_reference_population_context"]["reference_superpopulation"],
            "AFR",
        )
        self.assertEqual(
            result["sample_evidence"]["pharmacogene_determination"]["not_determined_hla_alleles"],
            ["HLA-B*57:01"],
        )
        hla_rows = [row for row in result["medication_review_matrix"]["rows"] if row["gene"] == "HLA-B"]
        self.assertTrue(hla_rows)
        for row in hla_rows:
            self.assertEqual(row["sample_relevance"]["state"], "hla_allele_not_determined_from_this_data_type")
        self.assertIn(
            "hla_allele_not_determined_from_this_data_type:do_not_imply_clinical_negative",
            result["evidence_envelope"]["guidance"],
        )

    def test_tag_on_the_opposite_strand_is_reported_as_unresolved(self) -> None:
        self._select_active_genome(_COMPLEMENT_STRAND_ROWS)
        with _public_sources(["HLA-B"]):
            result = call_operation("pharmacogenomics.review_medication", {"drug": "abacavir"})

        record = self._records(result)["HLA-B*57:01"]
        self.assertEqual(record["determination_state"], "proxy_tag_allele_representation_unresolved")
        self.assertEqual(record["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(record["observation"]["observed_alleles"], ["A", "C"])

    def test_carbamazepine_hla_alleles_are_out_of_scope_for_this_data_type(self) -> None:
        self._select_active_genome(_TAG_CARRIER_ROWS)
        with _public_sources(["HLA-A", "HLA-B"]):
            result = call_operation("pharmacogenomics.review_medication", {"drug": "carbamazepine"})

        records = self._records(result)
        b1502 = records["HLA-B*15:02"]
        self.assertEqual(b1502["determination_state"], "proxy_tag_not_assayed")
        self.assertEqual(b1502["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(b1502["proxy_tag"]["rsid"], "rs144012689")
        a3101 = records["HLA-A*31:01"]
        self.assertEqual(a3101["determination_state"], "no_implemented_proxy_tag")
        self.assertEqual(a3101["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(a3101["no_proxy_tag_reason"], "no_validated_tag_marker_implemented")
        self.assertEqual(
            result["sample_evidence"]["pharmacogene_determination"]["not_determined_hla_alleles"],
            ["HLA-A*31:01", "HLA-B*15:02"],
        )
        self.assertIn(
            "hla_allele_not_determined_from_this_data_type:do_not_imply_clinical_negative",
            result["evidence_envelope"]["guidance"],
        )

    def test_public_only_review_states_the_typing_requirement_without_a_sample_claim(self) -> None:
        with _public_sources(["HLA-B"]):
            result = review_medication_interaction(drug="allopurinol")

        record = self._records(result)["HLA-B*58:01"]
        self.assertEqual(record["determination_state"], "no_sample_context")
        self.assertNotIn("coverage_state", record)
        self.assertNotIn("observation", record)
        self.assertEqual(record["proxy_tag"]["rsid"], "rs9263726")
        self.assertEqual(record["confirmation_required"], ["clinical_hla_typing"])
        states = {
            row["sample_relevance"]["state"]
            for row in result["medication_review_matrix"]["rows"]
            if row["gene"] == "HLA-B"
        }
        self.assertEqual(states, {"sample_context_not_requested"})

    def test_presented_review_keeps_the_determination_state_and_its_sources(self) -> None:
        self._select_active_genome(_TAG_CARRIER_ROWS)
        with _public_sources(["HLA-B"]):
            result = call_operation("pharmacogenomics.review_medication", {"drug": "abacavir"})
        presented = present_result("pharmacogenomics.review_medication", result)

        determination = presented["sample_evidence"]["pharmacogene_determination"]
        self.assertEqual(determination["proxy_tag_alleles"], ["HLA-B*57:01"])
        record = determination["records"][0]
        self.assertEqual(record["determination_state"], "proxy_tag_variant_allele_observed")
        self.assertEqual(record["proxy_tag_boundary"], "proxy_requires_clinical_hla_typing_to_confirm")
        self.assertTrue(record["proxy_tag"]["reported_performance"])
        self.assertTrue(record["sources"][0]["url"])
        self.assertIn(
            "hla_tag_snp_proxy_only:confirm_with_clinical_hla_typing_before_use",
            presented["evidence_envelope"]["guidance"],
        )
        presented_rows = [row for row in presented["medication_review_matrix"]["rows"] if row.get("gene") == "HLA-B"]
        self.assertTrue(presented_rows)
        self.assertEqual(
            presented_rows[0]["gene_determination"]["state"],
            "hla_proxy_tag_variant_allele_observed",
        )

    def test_gene_requirements_state_what_cannot_be_determined(self) -> None:
        cyp2d6 = call_operation("pharmacogenomics.describe_gene_requirements", {"gene": "CYP2D6"})
        scope = cyp2d6["records"][0]["determination_scope"]
        self.assertEqual(scope["determination_class"], "structural_variation_sensitive")
        self.assertEqual(scope["diplotype_assignment_rule"], "no_diplotype_from_active_genome_index")
        self.assertIn(
            "https://pharmcat.clinpgx.org/using/Calling-CYP2D6/",
            [source["url"] for source in scope["sources"]],
        )

        hla_b = call_operation("pharmacogenomics.describe_gene_requirements", {"gene": "HLA-B"})
        hla_scope = hla_b["records"][0]["determination_scope"]
        self.assertEqual(
            [item["hla_allele"] for item in hla_scope["hla_alleles"]],
            ["HLA-B*57:01", "HLA-B*58:01", "HLA-B*15:02"],
        )
        self.assertEqual(hla_scope["hla_alleles"][0]["proxy_tag"]["rsid"], "rs2395029")

    def test_marker_observation_state_separates_absence_from_other_alleles(self) -> None:
        self.assertEqual(
            pgx_determination.marker_observation_state(
                reference_allele="T", variant_allele="G", observed_alleles=["T", "G"]
            )["observation_state"],
            "variant_allele_observed",
        )
        self.assertEqual(
            pgx_determination.marker_observation_state(
                reference_allele="T", variant_allele="G", observed_alleles=["T", "T"]
            )["observation_state"],
            "reference_allele_observed",
        )
        self.assertEqual(
            pgx_determination.marker_observation_state(
                reference_allele="T", variant_allele="G", observed_alleles=["A", "A"]
            )["observation_state"],
            "observed_alleles_outside_definition",
        )
        self.assertEqual(
            pgx_determination.marker_observation_state(
                reference_allele="T", variant_allele="G", observed_alleles=[]
            )["observation_state"],
            "not_observed_in_active_genome_index",
        )

    def test_hla_records_are_scoped_to_the_drugs_their_curation_covers(self) -> None:
        self.assertEqual(
            [record["hla_allele"] for record in pgx_determination.hla_records_for_gene("HLA-B", drug="abacavir")],
            ["HLA-B*57:01"],
        )
        self.assertEqual(
            [record["hla_allele"] for record in pgx_determination.hla_records_for_gene("HLA-A", drug="allopurinol")],
            [],
        )
        self.assertEqual(
            [record["hla_allele"] for record in pgx_determination.hla_records_for_gene("HLA-A", drug="carbamazepine")],
            ["HLA-A*31:01"],
        )
