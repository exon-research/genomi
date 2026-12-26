"""An rsID resolves to build-specific public placements."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from genomi.capabilities.variant import rsid_coordinates
from genomi.operations import OperationError, call_operation
from genomi.runtime.libraries import manager as library_manager

from tests.support.runtime.genomi import GenomiRuntimeTestCase

_FETCH = "genomi.capabilities.variant.rsid_coordinates.fetch_json_with_trace"


def _ensembl(record: object, *, http_status: int | None = 200):
    """Stand in for the Ensembl fetch: return ``record`` and log one traced call."""

    def _fetch(base_url: str, path: str, *, raw_calls: list[dict], not_found_payload: object, **_: object) -> object:
        raw_calls.append({"url": f"{base_url}/{path}", "status": http_status})
        return not_found_payload if http_status == 404 else record

    return mock.patch(_FETCH, side_effect=_fetch)


def _snv_record(build: str, pos: int) -> dict:
    return {
        "name": "rs7903146",
        "var_class": "SNP",
        "mappings": [
            {
                "assembly_name": build,
                "seq_region_name": "10",
                "start": pos,
                "end": pos,
                "strand": 1,
                "allele_string": "C/G/T",
            },
            {
                "assembly_name": build,
                "seq_region_name": "CHR_HSCHR10_1_CTG2",
                "start": 5,
                "end": 5,
                "strand": 1,
                "allele_string": "C/G/T",
            },
        ],
    }


class RsidCoordinateTests(GenomiRuntimeTestCase):
    def test_single_base_substitution_returns_one_public_lookup_by_position(self) -> None:
        with _ensembl(_snv_record("GRCh37", 114758349)) as fetch:
            result = call_operation("variant.fetch_rsid_coordinates", {"rsid": "rs7903146", "genome_build": "GRCh37"})

        self.assertEqual(fetch.call_args.args[0], library_manager.api_base("ensembl-variation-grch37"))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["source"], "ensembl-variation-grch37")
        self.assertEqual(
            result["coordinates"],
            [
                {
                    "chrom": "10",
                    "start": 114758349,
                    "end": 114758349,
                    "strand": 1,
                    "alleles": ["C", "G", "T"],
                    "variant_class": "SNP",
                }
            ],
        )
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "evidence_present")
        self.assertEqual(
            envelope["next_actions"],
            [
                {
                    "action": "resolve_public_coordinate",
                    "operation": "variant.resolve",
                    "params": {
                        "chrom": "10", "pos": 114758349,
                        "genome_build": "GRCh37", "include_active_genome_index": False,
                    },
                },
                {
                    "action": "read_curated_marker_effect",
                    "operation": "health_markers.list_domains",
                    "params": {"domain_ids": ["type_2_diabetes_tcf7l2"]},
                },
            ],
        )

    def test_insertion_or_deletion_is_read_as_a_region(self) -> None:
        record = {
            "name": "rs333",
            "var_class": "deletion",
            "mappings": [
                {
                    "assembly_name": "GRCh38",
                    "seq_region_name": "3",
                    "start": 46373453,
                    "end": 46373484,
                    "strand": 1,
                    "allele_string": "GTCAGTATCAATTCTGGAAGAATTTCCAGACA/-",
                }
            ],
        }
        with _ensembl(record):
            result = call_operation("variant.fetch_rsid_coordinates", {"rsid": "rs333"})

        self.assertEqual(result["genome_build"], "GRCh38")
        self.assertEqual(
            result["evidence_envelope"]["next_actions"],
            [
                {
                    "action": "resolve_public_coordinate",
                    "operation": "variant.resolve",
                    "params": {
                        "region": "3:46373453-46373484",
                        "genome_build": "GRCh38", "include_active_genome_index": False,
                    },
                },
                {
                    "action": "compare_trait_associations",
                    "operation": "gwas.compare_variant_associations",
                    "params": {"variants": ["rs333"]},
                    "missing_inputs": ["phenotype"],
                },
            ],
        )

    def test_merged_rsid_reports_the_current_identifier(self) -> None:
        with _ensembl(_snv_record("GRCh38", 112998590)):
            result = call_operation("variant.fetch_rsid_coordinates", {"rsid": "rs12255372"})

        self.assertEqual(result["rsid"], "rs12255372")
        self.assertEqual(result["current_rsid"], "rs7903146")

    def test_rsid_the_source_does_not_hold_is_an_in_scope_empty_result(self) -> None:
        for http_status in (400, 404):
            with self.subTest(http_status=http_status), _ensembl(None, http_status=http_status):
                result = call_operation("variant.fetch_rsid_coordinates", {"rsid": "rs999999999999"})

                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["coverage_state"], "in_scope_empty")
                self.assertEqual(result["coordinates"], [])
                self.assertEqual(
                    result["evidence_envelope"]["guidance"],
                    ["rsid_coordinates_not_found:confirm_rsid_or_supply_chrom_and_pos"],
                )

    def test_unreachable_source_is_reported_as_unavailable(self) -> None:
        with _ensembl(None, http_status=None):
            result = call_operation("variant.fetch_rsid_coordinates", {"rsid": "rs7903146"})

        self.assertEqual(result["status"], "source_unavailable")
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
        self.assertEqual(result["evidence_envelope"]["next_actions"], [{"action": "retry_or_use_alternate_source"}])

    def test_genome_build_follows_the_approved_genome(self) -> None:
        source = Path("grch37_callset.vcf")
        source.write_text(
            "##fileformat=VCFv4.2\n##reference=human_g1k_v37.fasta\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE1\n"
            "10\t114758349\t.\tC\tT\t.\tPASS\t.\tGT:DP:GQ\t0/1:30:99\n",
            encoding="utf-8",
        )
        call_operation("genomi.parse_source", {"source": str(source)})

        with _ensembl(_snv_record("GRCh37", 114758349)):
            result = call_operation("variant.fetch_rsid_coordinates", {"rsid": "rs7903146"})

        self.assertEqual(result["genome_build"], "GRCh37")
        self.assertEqual(result["coordinates"][0]["start"], 114758349)

    def test_identifier_that_is_not_an_rsid_is_refused(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation("variant.fetch_rsid_coordinates", {"rsid": "APOE e4"})

        self.assertEqual(raised.exception.code, "invalid_params")

    def test_mappings_outside_the_primary_assembly_are_left_out(self) -> None:
        coordinates = rsid_coordinates._primary_assembly_coordinates(_snv_record("GRCh38", 112998590), "GRCh38")

        self.assertEqual([coordinate["chrom"] for coordinate in coordinates], ["10"])
