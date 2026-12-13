from itertools import combinations

from genomi.active_genome_index.dosage import dosage_for_variant
from genomi.capabilities.prs.call_loss import call_loss_distribution, valid_request
from genomi.operations import call_operation
from tests.support.capabilities.prs_contract import (
    PolygenicScoreTestBase,
    insert_prs_record,
    memory_prs_index,
    score_variant,
)


class ScoreSensitivityTests(PolygenicScoreTestBase):
    def test_observed_only_scenarios_and_unresolved_extremes(self):
        path = self._write_scoring_file()
        call_operation("prs.import_scoring_file", {"scoring_file": str(path)})
        self._select_approved_agi(self._write_indexed_vcf("small.vcf", include_positions={100, 400}))
        with self._tiny_thresholds():
            result = call_operation(
                "prs.calculate_score",
                {"pgs_id": "PGS900001", "call_loss": {"lost_counts": [1, 2], "thresholds": [1, 0.5]}},
            )
        score = result["score_result"]
        self.assertEqual(
            score["dosage_sensitivity"]["by_chromosome"],
            [
                {
                    "chrom": "1",
                    "matched_count": 2,
                    "unresolved_count": 2,
                    "observed_contribution": 1.0,
                    "unresolved_min": -0.5,
                    "unresolved_max": 2.0,
                }
            ],
        )
        first, both = score["call_loss"]["scenarios"]
        self.assertEqual(first["subsets"], 2)
        self.assertEqual(
            first["tails"], [{"threshold": 1, "below": 0, "above": 0}, {"threshold": 0.5, "below": 1, "above": 0}]
        )
        self.assertEqual(both["subsets"], 1)
        self.assertEqual(both["tails"][1]["below"], 1)

    def test_signed_tails_by_exhaustive_enumeration(self):
        for weights in [[-11, 2, 2, 0, 10, -3], [2, 3, 5], [-4, -5, -6], [0, 0, 0]]:
            terms = [
                dict(chrom="1", pos=i, effect_weight=w / 100, effect_allele_dosage=1)
                for i, w in enumerate(weights)
            ]
            counts = list(range(1, len(terms) + 1))
            result = call_loss_distribution(terms, {"lost_counts": counts, "thresholds": [0, 0.02, 0.043, 0.1]})
            for scenario in result["scenarios"]:
                changes = [-sum(s) for s in combinations(weights, scenario["lost_count"])]
                self.assertEqual(len(changes), scenario["subsets"])
                for row in scenario["tails"]:
                    t = row["threshold"] * 100
                    self.assertEqual(row["below"], sum(d < -t for d in changes))
                    self.assertEqual(row["above"], sum(d > t for d in changes))

    def test_ambiguous_or_excessive_inputs(self):
        term = dict(chrom="1", pos=1, effect_weight=1, effect_allele_dosage=1)
        request = {"lost_counts": [1], "thresholds": [0]}
        for rows, reason in [
            ([], "loss_count_exceeds_matched_loci"),
            ([term, term], "multiple_terms_per_matched_locus"),
            ([term, dict(term, pos=2, effect_weight=0.00000001)], "exact_distribution_size_limit"),
        ]:
            self.assertEqual(
                call_loss_distribution(rows, request), {"status": "out_of_scope_for_input", "reason": reason}
            )
        for thresholds in ([True], [], [0, 0], [-1], [float("nan")]):
            self.assertFalse(valid_request(dict(request, thresholds=thresholds)))

    def test_additive_model_is_validated_before_import(self):
        path = self._write_scoring_file()
        for flag, value, weight in [
            ("is_dominant", "TRUE", "1"),
            ("is_interaction", "TRUE", "0.2"),
            ("dosage_0_weight", "0", "1"),
            ("is_recessive", "FALSE", "inf"),
        ]:
            path.write_text(
                f"hm_chr\thm_pos\teffect_allele\tother_allele\teffect_weight\t{flag}\n1\t100\tC\tA\t{weight}\t{value}\n"
            )
            result = call_operation("prs.import_scoring_file", {"pgs_id": "PGS900001", "scoring_file": str(path)})
            self.assertEqual(result["status"], "invalid_scoring_file")

    def test_genotype_indices_are_unsigned(self):
        for gt, status in [("-1/0", "missing"), ("00/0", "matched"), ("0/1", "matched")]:
            db = memory_prs_index()
            self.addCleanup(db.close)
            insert_prs_record(db, pos=100, ref="A", alt="C,G", genotype=gt)
            result = dosage_for_variant(db, score_variant(pos=100, effect_allele="C", other_allele="A"))
            self.assertEqual(result["status"], status)
            if status == "missing":
                self.assertEqual(result["reason"], "unparseable_genotype")
            else:
                self.assertEqual(result["effect_allele_dosage"], int(gt == "0/1"))
