"""A variant no catalogue covers gets model predictions that state their model, scope, and limits."""

from __future__ import annotations

import gzip
import urllib.error
from pathlib import Path
from unittest import mock

from genomi.capabilities.gnomad import gene_constraint
from genomi.capabilities.variant import effect_prediction
from genomi.capabilities.variant.effect_evidence import effect_evidence_actions
from genomi.evidence import init_evidence_db
from genomi.interfaces.presentation import present_result
from genomi.operations import OperationError, call_operation
from genomi.runtime.libraries import manager as library_manager
from genomi.runtime.libraries import registry as library_registry
from genomi.runtime.sqlite_support import connect_sqlite

from tests.support.runtime.genomi import GenomiRuntimeTestCase

OPERATION = "variant.fetch_effect_predictions"
_ENSEMBL_POST = "genomi.capabilities.variant.effect_prediction.ensembl_vep.post_json"
_ENSEMBL_GET = "genomi.capabilities.variant.effect_prediction.ensembl_vep.fetch_json"
_GNOMAD_POST = "genomi.capabilities.gnomad.gene_constraint.post_json"

MTHFR = {"gene_symbol": "MTHFR", "gene_id": "ENSG00000177000", "transcript_id": "ENST00000376590"}
CFTR = {"gene_symbol": "CFTR", "gene_id": "ENSG00000001626", "transcript_id": "ENST00000003084"}
TCF7L2 = {"gene_symbol": "TCF7L2", "gene_id": "ENSG00000148737", "transcript_id": "ENST00000355995"}

MTHFR_CONSTRAINT = {
    "gene_id": "ENSG00000177000",
    "canonical_transcript_id": "ENST00000376590",
    "mane_select_transcript": {"ensembl_id": "ENST00000376590"},
    "gnomad_constraint": {
        "oe_lof": 0.72468,
        "oe_lof_upper": 0.917263,
        "oe_lof_percentile": 50,
        "pLI": 1.04e-12,
        "oe_mis": 0.85341,
        "mis_z": 1.83171,
        "flags": [],
    },
}
CFTR_CONSTRAINT = {
    "gene_id": "ENSG00000001626",
    "canonical_transcript_id": "ENST00000003084",
    "mane_select_transcript": None,
    "gnomad_constraint": {
        "oe_lof": 1.0903,
        "oe_lof_upper": 1.307,
        "oe_lof_percentile": None,
        "pLI": 3.7e-65,
        "oe_mis": 1.3219,
        "mis_z": -3.1397,
        "flags": ["mis_too_many"],
    },
}


def _consequence(gene: dict, terms: list[str], *, allele: str, mane_select: bool = True, **fields: object) -> dict:
    consequence = {**gene, "variant_allele": allele, "consequence_terms": terms, "canonical": 1, **fields}
    if mane_select:
        consequence["mane_select"] = "NM_000000.1"
    return consequence


def _vep_record(
    input_text: str,
    *,
    chrom: str,
    pos: int,
    allele_string: str,
    consequences: list[dict],
    variant_class: str = "SNV",
    most_severe: str | None = None,
) -> dict:
    return {
        "input": input_text,
        "seq_region_name": chrom,
        "start": pos,
        "end": pos,
        "allele_string": allele_string,
        "variant_class": variant_class,
        "most_severe_consequence": most_severe or consequences[0]["consequence_terms"][0],
        "transcript_consequences": consequences,
    }


def _mthfr_rsid_record() -> dict:
    return _vep_record(
        "rs1801133",
        chrom="1",
        pos=11796321,
        allele_string="G/A/C",
        consequences=[
            _consequence(
                MTHFR,
                ["missense_variant"],
                allele="A",
                hgvsp="ENSP00000365775.3:p.Ala222Val",
                alphamissense={"am_pathogenicity": 0.6324, "am_class": "likely_pathogenic"},
            ),
            _consequence(
                MTHFR,
                ["missense_variant"],
                allele="C",
                hgvsp="ENSP00000365775.3:p.Ala222Gly",
                alphamissense={"am_pathogenicity": 0.1266, "am_class": "likely_benign"},
            ),
        ],
    )


class _Sources:
    """Stand in for the Ensembl and gnomAD services and record what was sent to each."""

    def __init__(
        self,
        *,
        reference: dict[str, str] | None = None,
        by_region: list[dict] | None = None,
        by_id: list[dict] | None = None,
        genes: dict[str, dict | None] | None = None,
        ensembl_error: Exception | None = None,
        gnomad_error: Exception | None = None,
    ) -> None:
        self.reference = reference or {}
        self.by_region = by_region or []
        self.by_id = by_id or []
        self.genes = genes or {}
        self.ensembl_error = ensembl_error
        self.gnomad_error = gnomad_error
        self.ensembl_posts: list[tuple[str, dict]] = []
        self.gnomad_queries: list[str] = []

    def __enter__(self) -> _Sources:
        self._patches = [
            mock.patch(_ENSEMBL_POST, side_effect=self._ensembl_post),
            mock.patch(_ENSEMBL_GET, return_value={"release": 116}),
            mock.patch(_GNOMAD_POST, side_effect=self._gnomad_post),
        ]
        for patch in self._patches:
            patch.start()
        return self

    def __exit__(self, *_: object) -> None:
        for patch in self._patches:
            patch.stop()

    def posted(self, path: str) -> dict:
        return next(payload for url, payload in self.ensembl_posts if url.endswith(path))

    def _ensembl_post(self, url: str, payload: dict, *, timeout: int) -> list[dict]:
        self.ensembl_posts.append((url, payload))
        if self.ensembl_error is not None:
            raise self.ensembl_error
        if url.endswith("sequence/region/human"):
            return [
                {"query": region, "seq": self.reference[region]}
                for region in payload["regions"]
                if region in self.reference
            ]
        return self.by_region if url.endswith("vep/human/region") else self.by_id

    def _gnomad_post(self, url: str, payload: dict, *, timeout: int) -> dict:
        self.gnomad_queries.append(payload["query"])
        if self.gnomad_error is not None:
            raise self.gnomad_error
        requested = [
            part.split('"')[1] for part in payload["query"].split("gene(gene_id: ")[1:]
        ]
        return {"data": {f"gene_{index}": self.genes.get(gene_id) for index, gene_id in enumerate(requested)}}


class EffectPredictionTests(GenomiRuntimeTestCase):
    def test_missense_rsid_returns_one_alphamissense_record_per_alternate_allele(self) -> None:
        with _Sources(by_id=[_mthfr_rsid_record()], genes={"ENSG00000177000": MTHFR_CONSTRAINT}) as sources:
            result = call_operation(OPERATION, {"variants": [{"rsid": "RS1801133"}]})

        url, payload = sources.ensembl_posts[0]
        self.assertEqual(url, library_manager.api_base("ensembl-vep") + "/vep/human/id")
        self.assertEqual(payload["ids"], ["rs1801133"])
        self.assertEqual((payload["AlphaMissense"], payload["LoF"], payload["pick_allele"]), (1, 1, 1))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["coverage_state"], "data_returned")
        self.assertEqual(result["evidence_kind"], "computational_prediction")
        self.assertEqual(result["ensembl_release"], 116)
        self.assertEqual(
            result["variant_predictions"][0],
            {
                "input": {"rsid": "RS1801133"},
                "coverage_state": "data_returned",
                "chrom": "1",
                "pos": 11796321,
                "ref": "G",
                "alt": "A",
                "variant_class": "SNV",
                "consequence_terms": ["missense_variant"],
                "gene_symbol": "MTHFR",
                "gene_id": "ENSG00000177000",
                "transcript_id": "ENST00000376590",
                "transcript_basis": "mane_select",
                "hgvsp": "ENSP00000365775.3:p.Ala222Val",
                "predictions": {
                    "alphamissense": {"coverage_state": "data_returned", "score": 0.6324, "class": "likely_pathogenic"},
                    "loftee": {"coverage_state": "out_of_scope_for_input"},
                },
                "gene_constraint": {
                    "coverage_state": "data_returned",
                    "transcript_id": "ENST00000376590",
                    "loeuf": 0.9173,
                    "loeuf_percentile": 50,
                    "pli": 0.0,
                    "observed_expected_loss_of_function": 0.7247,
                    "observed_expected_missense": 0.8534,
                    "missense_z": 1.8317,
                },
            },
        )
        second = result["variant_predictions"][1]
        self.assertEqual((second["alt"], second["predictions"]["alphamissense"]["class"]), ("C", "likely_benign"))
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "evidence_present")
        self.assertEqual(envelope["answer_readiness"], "scoped_answer_only")
        self.assertEqual(envelope["guidance"], ["computational_prediction:do_not_report_as_clinical_classification"])
        self.assertEqual(envelope["coverage"]["consulted_sources"], ["ensembl-vep", "gnomad"])
        self.assertEqual(envelope["observations"]["prediction_record_count"], 2)

    def test_result_declares_each_model_with_its_release_licence_thresholds_and_scope(self) -> None:
        with _Sources(by_id=[_mthfr_rsid_record()], genes={"ENSG00000177000": MTHFR_CONSTRAINT}):
            result = call_operation(OPERATION, {"variants": [{"rsid": "rs1801133"}]})

        models = {model["model"]: model for model in result["models"]}
        alphamissense = models["alphamissense"]
        self.assertEqual(alphamissense["licence"], "CC-BY-4.0")
        self.assertEqual(alphamissense["version"], "AlphaMissense Database 2023 release (doi:10.5281/zenodo.10813168)")
        self.assertEqual(
            alphamissense["covers_only"], {"consequence_terms": ["missense_variant"], "variant_classes": ["SNV"]}
        )
        self.assertEqual(
            alphamissense["published_thresholds"],
            [
                {"class": "likely_benign", "score_below": 0.34},
                {"class": "ambiguous", "score_at_least": 0.34, "score_at_most": 0.564},
                {"class": "likely_pathogenic", "score_above": 0.564},
            ],
        )
        self.assertEqual(alphamissense["clinical_use"], "not_validated_by_model_authors")
        self.assertEqual(
            models["loftee"]["covers_only"],
            {"consequence_terms": ["stop_gained", "frameshift_variant", "splice_donor_variant", "splice_acceptor_variant"]},
        )
        constraint = models["gnomad_gene_constraint"]
        self.assertEqual((constraint["applies_to"], constraint["version"]), ("gene", "gnomAD v4.1 constraint"))
        self.assertEqual(
            constraint["published_thresholds"],
            [
                {"metric": "loeuf", "below": 0.45, "meaning": "constrained_against_loss_of_function"},
                {"metric": "pli", "above": 0.9, "meaning": "loss_of_function_intolerant"},
            ],
        )

    def test_stop_gained_allele_is_rated_by_loftee_and_outside_alphamissense(self) -> None:
        line = "7 117587778 . G T . . ."
        record = _vep_record(
            line,
            chrom="7",
            pos=117587778,
            allele_string="G/T",
            consequences=[_consequence(CFTR, ["stop_gained"], allele="T", lof="HC")],
        )
        with _Sources(
            reference={"7:117587778..117587778:1": "G"}, by_region=[record], genes={"ENSG00000001626": CFTR_CONSTRAINT}
        ) as sources:
            result = call_operation(
                OPERATION, {"variants": [{"chrom": "chr7", "pos": 117587778, "ref": "g", "alt": "t"}]}
            )

        self.assertEqual(sources.posted("sequence/region/human")["regions"], ["7:117587778..117587778:1"])
        self.assertEqual(sources.posted("vep/human/region")["variants"], [line])
        prediction = result["variant_predictions"][0]
        self.assertEqual(prediction["input"], {"chrom": "chr7", "pos": 117587778, "ref": "g", "alt": "t"})
        self.assertEqual(
            (prediction["chrom"], prediction["pos"], prediction["ref"], prediction["alt"]), ("7", 117587778, "G", "T")
        )
        self.assertEqual(
            prediction["predictions"],
            {
                "alphamissense": {"coverage_state": "out_of_scope_for_input"},
                "loftee": {"coverage_state": "data_returned", "class": "high_confidence"},
            },
        )
        self.assertEqual(prediction["gene_constraint"]["flags"], ["mis_too_many"])

    def test_low_confidence_loftee_call_names_the_filters_it_failed(self) -> None:
        line = "7 117667000 . G T . . ."
        record = _vep_record(
            line,
            chrom="7",
            pos=117667000,
            allele_string="G/T",
            consequences=[
                _consequence(CFTR, ["stop_gained"], allele="T", lof="LC", lof_filter="END_TRUNC", lof_flags="SINGLE_EXON")
            ],
        )
        with _Sources(reference={"7:117667000..117667000:1": "G"}, by_region=[record]):
            result = call_operation(OPERATION, {"variants": [{"chrom": "7", "pos": 117667000, "ref": "G", "alt": "T"}]})

        self.assertEqual(
            result["variant_predictions"][0]["predictions"]["loftee"],
            {
                "coverage_state": "data_returned",
                "class": "low_confidence",
                "failed_filters": ["END_TRUNC"],
                "flags": ["SINGLE_EXON"],
            },
        )
        self.assertEqual(result["variant_predictions"][0]["gene_constraint"], {"coverage_state": "in_scope_empty"})

    def test_variant_type_no_model_covers_is_out_of_scope_and_carries_no_gene_constraint(self) -> None:
        line = "10 112998590 . C T . . ."
        record = _vep_record(
            line,
            chrom="10",
            pos=112998590,
            allele_string="C/T",
            consequences=[_consequence(TCF7L2, ["intron_variant"], allele="T")],
        )
        with _Sources(reference={"10:112998590..112998590:1": "C"}, by_region=[record]) as sources:
            result = call_operation(
                OPERATION, {"variants": [{"chrom": "10", "pos": 112998590, "ref": "C", "alt": "T"}]}
            )

        self.assertEqual(sources.gnomad_queries, [])
        self.assertEqual(result["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(
            result["variant_predictions"],
            [
                {
                    "input": {"chrom": "10", "pos": 112998590, "ref": "C", "alt": "T"},
                    "coverage_state": "out_of_scope_for_input",
                    "reason": "variant_type_outside_every_model_scope",
                    "chrom": "10",
                    "pos": 112998590,
                    "ref": "C",
                    "alt": "T",
                    "variant_class": "SNV",
                    "consequence_terms": ["intron_variant"],
                    "gene_symbol": "TCF7L2",
                    "gene_id": "ENSG00000148737",
                    "transcript_id": "ENST00000355995",
                    "transcript_basis": "mane_select",
                    "predictions": {
                        "alphamissense": {"coverage_state": "out_of_scope_for_input"},
                        "loftee": {"coverage_state": "out_of_scope_for_input"},
                    },
                }
            ],
        )
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertEqual(envelope["guidance"], ["variant_outside_model_scope:do_not_read_missing_prediction_as_benign"])
        self.assertEqual(envelope["coverage"]["consulted_sources"], ["ensembl-vep"])

    def test_multi_nucleotide_missense_is_outside_alphamissense(self) -> None:
        line = "1 11796321 . GC AT . . ."
        record = _vep_record(
            line,
            chrom="1",
            pos=11796321,
            allele_string="GC/AT",
            variant_class="substitution",
            consequences=[_consequence(MTHFR, ["missense_variant"], allele="AT")],
        )
        with _Sources(reference={"1:11796321..11796322:1": "GC"}, by_region=[record]):
            result = call_operation(OPERATION, {"variants": [{"chrom": "1", "pos": 11796321, "ref": "GC", "alt": "AT"}]})

        self.assertEqual(
            result["variant_predictions"][0]["predictions"]["alphamissense"], {"coverage_state": "out_of_scope_for_input"}
        )

    def test_missense_variant_the_source_has_no_score_for_is_in_scope_empty(self) -> None:
        line = "1 11796322 . C T . . ."
        record = _vep_record(
            line,
            chrom="1",
            pos=11796322,
            allele_string="C/T",
            consequences=[_consequence(MTHFR, ["missense_variant"], allele="T", mane_select=False)],
        )
        with _Sources(
            reference={"1:11796322..11796322:1": "C"}, by_region=[record], genes={"ENSG00000177000": MTHFR_CONSTRAINT}
        ):
            result = call_operation(OPERATION, {"variants": [{"chrom": "1", "pos": 11796322, "ref": "C", "alt": "T"}]})

        prediction = result["variant_predictions"][0]
        self.assertEqual(
            (prediction["coverage_state"], prediction["reason"], prediction["transcript_basis"]),
            ("in_scope_empty", "prediction_missing_from_source", "ensembl_canonical"),
        )
        self.assertEqual(prediction["predictions"]["alphamissense"], {"coverage_state": "in_scope_empty"})
        envelope = result["evidence_envelope"]
        self.assertEqual(result["coverage_state"], "in_scope_empty")
        self.assertEqual(envelope["finding_state"], "not_observed_in_consulted_scope")
        self.assertEqual(envelope["guidance"], ["prediction_not_in_source:do_not_read_missing_prediction_as_benign"])
        self.assertEqual(envelope["negative_inference"]["allowed"], False)

    def test_rsid_the_source_does_not_hold_is_in_scope_empty(self) -> None:
        with _Sources(by_id=[_mthfr_rsid_record()], genes={"ENSG00000177000": MTHFR_CONSTRAINT}):
            result = call_operation(OPERATION, {"variants": [{"rsid": "rs999999999999"}, {"rsid": "rs1801133"}]})

        self.assertEqual(
            result["variant_predictions"][0],
            {
                "input": {"rsid": "rs999999999999"},
                "coverage_state": "in_scope_empty",
                "reason": "variant_not_annotated_by_source",
            },
        )
        self.assertEqual(
            result["evidence_envelope"]["guidance"],
            [
                "computational_prediction:do_not_report_as_clinical_classification",
                "prediction_not_in_source:do_not_read_missing_prediction_as_benign",
            ],
        )
        self.assertEqual(
            result["evidence_envelope"]["observations"],
            {
                "variant_count": 2,
                "prediction_record_count": 3,
                "data_returned_count": 2,
                "in_scope_empty_count": 1,
                "out_of_scope_for_input_count": 0,
            },
        )

    def test_reference_allele_that_does_not_match_the_build_is_refused_before_annotation(self) -> None:
        line = "7 117587778 . G T . . ."
        record = _vep_record(
            line,
            chrom="7",
            pos=117587778,
            allele_string="G/T",
            consequences=[_consequence(CFTR, ["stop_gained"], allele="T", lof="HC")],
        )
        mismatched = {"chrom": "1", "pos": 11796321, "ref": "T", "alt": "A"}
        with _Sources(
            reference={"7:117587778..117587778:1": "G", "1:11796321..11796321:1": "G"},
            by_region=[record],
            genes={"ENSG00000001626": CFTR_CONSTRAINT},
        ) as sources:
            result = call_operation(
                OPERATION, {"variants": [mismatched, {"chrom": "7", "pos": 117587778, "ref": "G", "alt": "T"}]}
            )

        self.assertEqual(sources.posted("vep/human/region")["variants"], [line])
        self.assertEqual(
            result["variant_predictions"][0],
            {
                "input": mismatched,
                "coverage_state": "out_of_scope_for_input",
                "reason": "reference_allele_mismatch",
                "reference_allele": "G",
            },
        )
        self.assertEqual(
            result["evidence_envelope"]["next_actions"],
            [{"action": "confirm_genome_build_and_alleles", "variants": [mismatched]}],
        )

    def test_alleles_no_source_can_read_are_refused_without_contacting_a_source(self) -> None:
        variants = [
            {"chrom": "GL000219.1", "pos": 100, "ref": "C", "alt": "T"},
            {"chrom": "2", "pos": 5000, "ref": "C", "alt": "<DEL>"},
        ]
        with _Sources() as sources:
            result = call_operation(OPERATION, {"variants": variants})

        self.assertEqual((sources.ensembl_posts, sources.gnomad_queries), ([], []))
        self.assertEqual(
            [(prediction["coverage_state"], prediction["reason"]) for prediction in result["variant_predictions"]],
            [
                ("out_of_scope_for_input", "chromosome_outside_primary_assembly"),
                ("out_of_scope_for_input", "allele_not_a_short_nucleotide_sequence"),
            ],
        )
        self.assertEqual(result["evidence_envelope"]["coverage"]["consulted_sources"], [])

    def test_grch37_uses_its_own_host_and_constraint_release_and_names_classes_as_published(self) -> None:
        record = _vep_record(
            "rs1801133",
            chrom="1",
            pos=11856378,
            allele_string="G/A",
            consequences=[
                _consequence(
                    MTHFR,
                    ["missense_variant"],
                    allele="A",
                    mane_select=False,
                    alphamissense={"am_pathogenicity": 0.6324, "am_class": "pathogenic"},
                )
            ],
        )
        with _Sources(by_id=[record], genes={"ENSG00000177000": MTHFR_CONSTRAINT}) as sources:
            result = call_operation(OPERATION, {"variants": [{"rsid": "rs1801133"}], "genome_build": "GRCh37"})

        self.assertEqual(sources.ensembl_posts[0][0], library_manager.api_base("ensembl-vep-grch37") + "/vep/human/id")
        self.assertIn("reference_genome: GRCh37", sources.gnomad_queries[0])
        self.assertEqual(result["variant_predictions"][0]["predictions"]["alphamissense"]["class"], "likely_pathogenic")
        constraint = next(model for model in result["models"] if model["model"] == "gnomad_gene_constraint")
        self.assertEqual(constraint["version"], "gnomAD v2.1.1 constraint")
        self.assertEqual(constraint["published_thresholds"][0]["below"], 0.35)
        self.assertEqual(result["evidence_envelope"]["coverage"]["consulted_sources"], ["ensembl-vep-grch37", "gnomad"])

    def test_genome_build_follows_the_approved_genome(self) -> None:
        source = self.genomi_home.parent / "grch37_callset.vcf"
        source.write_text(
            "##fileformat=VCFv4.2\n##reference=human_g1k_v37.fasta\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE1\n"
            "1\t11856378\t.\tG\tA\t.\tPASS\t.\tGT:DP:GQ\t0/1:30:99\n",
            encoding="utf-8",
        )
        call_operation("genomi.parse_source", {"source": str(source)})

        with _Sources():
            result = call_operation(OPERATION, {"variants": [{"rsid": "rs1801133"}]})

        self.assertEqual(result["genome_build"], "GRCh37")
        defaults = {item["parameter"]: item["value"] for item in result["defaults_applied"]}
        self.assertEqual(defaults["genome_build"], "GRCh37")

    def test_unreachable_ensembl_is_reported_as_unavailable(self) -> None:
        with _Sources(ensembl_error=urllib.error.URLError("unreachable")):
            result = call_operation(OPERATION, {"variants": [{"rsid": "rs1801133"}]})

        self.assertEqual(result["status"], "source_unavailable")
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertEqual(envelope["guidance"], ["source_unavailable:retry_or_use_alternate_source"])
        self.assertEqual(envelope["coverage"]["unavailable_sources"], ["ensembl-vep"])
        self.assertEqual(envelope["next_actions"], [{"action": "retry_or_use_alternate_source"}])

    def test_unreachable_gnomad_keeps_the_predictions_and_marks_constraint_unavailable(self) -> None:
        with _Sources(by_id=[_mthfr_rsid_record()], gnomad_error=TimeoutError("timed out")):
            result = call_operation(OPERATION, {"variants": [{"rsid": "rs1801133"}]})

        prediction = result["variant_predictions"][0]
        self.assertEqual(prediction["predictions"]["alphamissense"]["score"], 0.6324)
        self.assertEqual(prediction["gene_constraint"], {"coverage_state": "source_unavailable"})
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["coverage"]["unavailable_sources"], ["gnomad"])
        self.assertEqual(
            envelope["guidance"],
            [
                "computational_prediction:do_not_report_as_clinical_classification",
                "source_unavailable:retry_or_use_alternate_source",
            ],
        )
        self.assertEqual(
            envelope["next_actions"], [{"action": "retry_or_use_alternate_source", "sources": ["gnomad"]}]
        )

    def test_presented_result_leads_with_the_envelope_and_keeps_every_record(self) -> None:
        records = [
            _vep_record(
                f"rs{number}",
                chrom="1",
                pos=11796321 + number,
                allele_string="G/A",
                consequences=[
                    _consequence(
                        MTHFR,
                        ["missense_variant"],
                        allele="A",
                        alphamissense={"am_pathogenicity": 0.2, "am_class": "likely_benign"},
                    )
                ],
            )
            for number in range(1, 41)
        ]
        with _Sources(by_id=records, genes={"ENSG00000177000": MTHFR_CONSTRAINT}):
            result = call_operation(OPERATION, {"variants": [{"rsid": f"rs{number}"} for number in range(1, 41)]})

        presented = present_result(OPERATION, result)

        self.assertEqual(list(presented)[:2], ["headline", "evidence_envelope"])
        self.assertEqual(len(presented["variant_predictions"]), 40)
        self.assertEqual(presented["variant_predictions"][39]["gene_constraint"]["loeuf"], 0.9173)
        self.assertEqual(len(presented["models"]), 3)

    def test_requests_that_are_not_a_variant_list_are_refused(self) -> None:
        requests = [
            {"variants": []},
            {"variants": [{"rsid": f"rs{number}"} for number in range(1, 52)]},
            {"variants": [{"rsid": "APOE e4"}]},
            {"variants": [{"rsid": "rs1801133", "chrom": "1"}]},
            {"variants": [{"chrom": "1", "pos": 0, "ref": "G", "alt": "A"}]},
            {"variants": ["rs1801133"]},
            {"variants": [{"rsid": "rs1801133"}], "genome_build": "hg19"},
        ]
        for params in requests:
            with self.subTest(params=params), _Sources() as sources:
                with self.assertRaises(OperationError) as raised:
                    call_operation(OPERATION, params)

                self.assertEqual(raised.exception.code, "invalid_params")
                self.assertEqual(sources.ensembl_posts, [])

    def test_malformed_variant_error_names_the_accepted_forms(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation(OPERATION, {"variants": [{"rsid": "rs1801133"}, {"chrom": "1", "pos": 5}]})

        self.assertEqual(
            raised.exception.details,
            {"accepted_variant_forms": [["rsid"], ["chrom", "pos", "ref", "alt"]], "variant_index": 1},
        )


class GeneConstraintTests(GenomiRuntimeTestCase):
    def test_only_gene_identifiers_are_sent_and_each_gene_is_reported(self) -> None:
        genes = {
            "ENSG00000177000": MTHFR_CONSTRAINT,
            "ENSG00000234001": {"gene_id": "ENSG00000234001", "gnomad_constraint": None},
            "ENSG00000111111": {
                "gene_id": "ENSG00000111111",
                "gnomad_constraint": {"oe_lof_upper": 1.0, "pLI": 0.1, "flags": ["no_exp_lof"]},
            },
        }
        with _Sources(genes=genes) as sources:
            constraint = gene_constraint.fetch_gene_constraint(
                ["ENSG00000177000", "ENSG00000234001", "ENSG00000111111", "ENSG00000999999", "ENSG00000177000"],
                genome_build="GRCh38",
            )

        self.assertEqual(
            sources.gnomad_queries[0].count("gene(gene_id:"), 4, "one selection per distinct gene"
        )
        self.assertIn('gene(gene_id: "ENSG00000177000", reference_genome: GRCh38)', sources.gnomad_queries[0])
        self.assertEqual(constraint["ENSG00000177000"]["loeuf"], 0.9173)
        self.assertEqual(constraint["ENSG00000177000"]["transcript_id"], "ENST00000376590")
        self.assertEqual(
            {gene_id: record["coverage_state"] for gene_id, record in constraint.items()},
            {
                "ENSG00000177000": "data_returned",
                "ENSG00000234001": "in_scope_empty",
                "ENSG00000111111": "in_scope_empty",
                "ENSG00000999999": "in_scope_empty",
            },
        )

    def test_reply_without_gene_data_is_an_unavailable_source(self) -> None:
        with mock.patch(_GNOMAD_POST, return_value={"errors": [{"message": "rate limited"}]}):
            with self.assertRaises(gene_constraint.GeneConstraintUnavailableError):
                gene_constraint.fetch_gene_constraint(["ENSG00000177000"], genome_build="GRCh38")


class EffectEvidenceActionTests(GenomiRuntimeTestCase):
    def test_rsid_without_clinvar_record_points_to_associations_and_predictions(self) -> None:
        self.assertEqual(
            effect_evidence_actions(rsid="rs333", genome_build="GRCh38", clinvar_record_found=False),
            [
                {
                    "action": "compare_trait_associations",
                    "operation": "gwas.compare_variant_associations",
                    "params": {"variants": ["rs333"]},
                    "missing_inputs": ["phenotype"],
                },
                {
                    "action": "fetch_computational_effect_predictions",
                    "operation": OPERATION,
                    "params": {"variants": [{"rsid": "rs333"}], "genome_build": "GRCh38"},
                },
            ],
        )

    def test_exact_allele_without_clinvar_record_points_to_predictions_for_that_allele(self) -> None:
        self.assertEqual(
            effect_evidence_actions(
                genome_build="GRCh37", chrom="1", pos=100, ref="A", alt="G", clinvar_record_found=False
            ),
            [
                {
                    "action": "fetch_computational_effect_predictions",
                    "operation": OPERATION,
                    "params": {
                        "variants": [{"chrom": "1", "pos": 100, "ref": "A", "alt": "G"}],
                        "genome_build": "GRCh37",
                    },
                }
            ],
        )

    def test_prediction_action_needs_an_allele_and_a_clinvar_lookup_that_found_no_record(self) -> None:
        allele = {"chrom": "1", "pos": 100, "ref": "A", "alt": "G", "genome_build": "GRCh38"}

        self.assertEqual(effect_evidence_actions(**allele, clinvar_record_found=True), [])
        self.assertEqual(effect_evidence_actions(**allele), [], "ClinVar was not consulted")
        self.assertEqual(
            effect_evidence_actions(chrom="1", pos=100, genome_build="GRCh38", clinvar_record_found=False), []
        )

    def test_public_curated_marker_points_to_cited_domain_evidence(self) -> None:
        self.assertEqual(
            effect_evidence_actions(rsid="rs7903146", genome_build="GRCh38"),
            [
                {
                    "action": "read_curated_marker_effect",
                    "operation": "health_markers.list_domains",
                    "params": {"domain_ids": ["type_2_diabetes_tcf7l2"]},
                }
            ],
        )

    def test_action_params_are_accepted_by_the_prediction_operation(self) -> None:
        action = effect_evidence_actions(
            genome_build="GRCh38", chrom="1", pos=100, ref="A", alt="G", clinvar_record_found=False
        )[0]

        self.assertEqual(
            effect_prediction.parse_variant_inputs(action["params"]["variants"]),
            [{"given": {"chrom": "1", "pos": 100, "ref": "A", "alt": "G"}, "chrom": "1", "pos": 100, "ref": "A", "alt": "G"}],
        )


class VariantResolvePredictionActionTests(GenomiRuntimeTestCase):
    def _install_clinvar_library(self, *, index: bool = True) -> None:
        path = self.genomi_home / library_registry.get("clinvar-grch38").required_paths[0]
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt") as handle:
            handle.write(
                "##fileformat=VCFv4.2\n##reference=GRCh38\n##fileDate=20260105\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
                "1\t101\t9999\tC\tT\t.\t.\tRS=7;CLNSIG=Uncertain_significance\n"
            )
        if index:
            library_manager.materialize_clinvar_index("GRCh38")

    def test_an_unindexed_library_cannot_establish_a_missing_public_record(self) -> None:
        self._install_clinvar_library(index=False)
        result = call_operation("variant.resolve", {"chrom": "1", "pos": 101, "ref": "C", "alt": "T"})
        self.assertEqual(self._prediction_actions(result), [])
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
        self.assertIn("clinvar", result["evidence_envelope"]["coverage"]["unavailable_sources"])

    def _shared_db(self, *, clinvar_allele: tuple[str, int, str, str] | None = None) -> Path:
        shared_db = self.genomi_home / "shared-evidence.sqlite"
        init_evidence_db(shared_db)
        if clinvar_allele is not None:
            with connect_sqlite(shared_db) as connection:
                connection.execute(
                    """
                    insert into clinvar_variants(
                        chrom, pos, ref, alt, genome_build, clinvar_id, allele_id,
                        clinical_significance, review_status, conditions, gene_info,
                        hgvs, raw_info_json, source_path, source_version, imported_at
                    )
                    values (?, ?, ?, ?, 'GRCh38', 'VCV000001', 'CA1', 'Uncertain significance',
                            'criteria provided, single submitter', 'Example condition', 'GENE1:1',
                            'NC_000001.11:g.100A>G', '{}', 'clinvar.vcf.gz', 'test', '2026-01-01T00:00:00Z')
                    """,
                    clinvar_allele,
                )
        return shared_db

    def _prediction_actions(self, result: dict) -> list[dict]:
        return [
            action
            for action in result["evidence_envelope"]["next_actions"]
            if action.get("operation") == OPERATION
        ]

    def test_exact_allele_without_clinvar_record_points_to_predictions(self) -> None:
        self._install_clinvar_library()

        result = call_operation(
            "variant.resolve",
            {"chrom": "1", "pos": 100, "ref": "A", "alt": "G", "shared_db": str(self._shared_db())},
        )

        self.assertEqual(
            self._prediction_actions(result),
            [
                {
                    "action": "fetch_computational_effect_predictions",
                    "operation": OPERATION,
                    "params": {
                        "variants": [{"chrom": "1", "pos": 100, "ref": "A", "alt": "G"}],
                        "genome_build": "GRCh38",
                    },
                }
            ],
        )

    def test_exact_allele_with_clinvar_record_keeps_to_the_record(self) -> None:
        shared_db = self._shared_db(clinvar_allele=("1", 100, "A", "G"))

        result = call_operation(
            "variant.resolve", {"chrom": "1", "pos": 100, "ref": "A", "alt": "G", "shared_db": str(shared_db)}
        )

        self.assertEqual(len(result["public_context"]["clinvar_by_allele"]), 1)
        self.assertEqual(result["evidence_envelope"]["next_actions"], [])

    def test_allele_read_without_the_clinvar_library_points_to_installing_it(self) -> None:
        result = call_operation(
            "variant.resolve",
            {"chrom": "1", "pos": 100, "ref": "A", "alt": "G", "shared_db": str(self._shared_db())},
        )

        self.assertEqual(
            [action["action"] for action in result["evidence_envelope"]["next_actions"]], ["install_library"]
        )

    def test_position_read_points_to_predictions_for_the_allele_the_genome_carries(self) -> None:
        source = self.genomi_home.parent / "callset.vcf"
        source.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh38\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE1\n"
            "1\t100\t.\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:30:99\n",
            encoding="utf-8",
        )
        call_operation("genomi.parse_source", {"source": str(source)})
        self._install_clinvar_library()

        result = call_operation("variant.resolve", {"chrom": "1", "pos": 100})

        self.assertEqual(result["sample_context"]["count"], 1)
        self.assertEqual(
            self._prediction_actions(result),
            [
                {
                    "action": "fetch_computational_effect_predictions",
                    "operation": OPERATION,
                    "params": {
                        "variants": [{"chrom": "1", "pos": 100, "ref": "A", "alt": "G"}],
                        "genome_build": "GRCh38",
                    },
                }
            ],
        )

    def test_position_followups_select_carried_alleles_by_chromosome(self):
        source = self.genomi_home.parent / "panel.vcf"
        source.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh38\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE1\n"
            "1\t100\t.\tA\tC,G\t.\tPASS\t.\tGT:DP:GQ\t0/2:30:99\n"
            "2\t100\t.\tT\tA\t.\tPASS\t.\tGT:DP:GQ\t0/0:30:99\n"
            "3\t100\t.\tC\tG\t.\tPASS\t.\tGT:DP:GQ\t1/3:30:99\n",
            encoding="utf-8",
        )
        call_operation("genomi.parse_source", {"source": str(source)})
        self._install_clinvar_library()
        result = call_operation("variant.resolve", {"query": "chr1:100 chr2:100 chr3:100"})
        actions = self._prediction_actions(result)
        self.assertEqual([a["params"]["variants"] for a in actions], [[dict(chrom="1", pos=100, ref="A", alt="G")]])
