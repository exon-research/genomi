from __future__ import annotations

import gzip
import math
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.capabilities.ancestry import reference_panels
from genomi.capabilities.prs import reference_distribution
from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation
from genomi.runtime.libraries import reference_genotypes as panel_genotypes
from genomi.runtime.liftover import chain_file_path, get_liftover
from genomi.runtime.sqlite_support import connect_sqlite
from tests.support.capabilities import prs_reference
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase

PGS_ID = prs_reference.PGS_ID


def _rank_percentile(value: float, reference: np.ndarray) -> float:
    below = float(np.sum(reference < value))
    equal = float(np.sum(reference == value))
    return 100.0 * (below + 0.5 * equal + 0.5) / (len(reference) + 1.0)


class AncestryAdjustedPositionTests(unittest.TestCase):
    """The statistics on constructed data whose right answer is known."""

    def setUp(self) -> None:
        rng = np.random.default_rng(11)
        # Two ancestry clusters along PC1; the score mean shifts by 6 and the spread triples between them.
        self.coordinates = np.vstack(
            [
                np.column_stack([rng.normal(-10.0, 0.5, 400), rng.normal(0.0, 1.0, 400)]),
                np.column_stack([rng.normal(10.0, 0.5, 400), rng.normal(0.0, 1.0, 400)]),
            ]
        )
        self.scores = np.concatenate([rng.normal(1.0, 1.0, 400), rng.normal(7.0, 3.0, 400)])

    def _position(self, score: float, pc1: float) -> dict:
        position = reference_distribution.ancestry_adjusted_position(
            person_score=score,
            person_coordinates=np.asarray([pc1, 0.0]),
            reference_scores=self.scores,
            reference_coordinates=self.coordinates,
        )
        assert position is not None
        return position

    def test_score_at_its_ancestry_mean_is_average_wherever_the_person_sits(self) -> None:
        first = self._position(1.0, -10.0)
        second = self._position(7.0, 10.0)

        self.assertAlmostEqual(first["z_score"], 0.0, delta=0.2)
        self.assertAlmostEqual(second["z_score"], 0.0, delta=0.2)
        self.assertAlmostEqual(first["percentile"], 50.0, delta=8.0)
        self.assertAlmostEqual(second["percentile"], 50.0, delta=8.0)

    def test_same_raw_score_reads_differently_by_ancestry(self) -> None:
        high_for_first_cluster = self._position(4.0, -10.0)
        low_for_second_cluster = self._position(4.0, 10.0)

        self.assertAlmostEqual(high_for_first_cluster["z_score"], 3.0, delta=0.5)
        self.assertAlmostEqual(low_for_second_cluster["z_score"], -1.0, delta=0.3)
        self.assertGreater(high_for_first_cluster["percentile"], 97.0)
        self.assertAlmostEqual(low_for_second_cluster["percentile"], 16.0, delta=6.0)

    def test_variance_is_adjusted_as_well_as_mean(self) -> None:
        # Three raw units above the mean is 3 SD in the tight cluster and 1 SD in the wide one.
        self.assertAlmostEqual(self._position(10.0, 10.0)["z_score"], 1.0, delta=0.3)

    def test_percentile_stays_inside_the_open_interval_at_the_extremes(self) -> None:
        self.assertGreater(self._position(-100.0, -10.0)["percentile"], 0.0)
        self.assertLess(self._position(100.0, 10.0)["percentile"], 100.0)

    def test_adjustment_preserves_exact_score_and_coordinate_ties(self) -> None:
        # Thirty of forty samples match this person exactly. Only the ten
        # remaining samples can contribute anything other than half a rank.
        for seed in (1, 7, 13):
            rng = np.random.default_rng(seed)
            coordinates = rng.normal(size=(40, 2))
            coordinates[:30] = coordinates[0]
            scores = rng.integers(-10, 10, size=40)
            scores[:30] = scores[0]
            ranks = set()
            for factor in (1.0, 0.1, 0.01):
                with self.subTest(seed=seed, factor=factor):
                    scaled = scores * factor
                    scaled = np.ldexp(scaled, -np.frexp(np.max(np.abs(scaled)))[1])
                    position = reference_distribution.ancestry_adjusted_position(
                        person_score=float(scaled[0]), person_coordinates=coordinates[0],
                        reference_scores=scaled, reference_coordinates=coordinates,
                    )
                    percentile = position["percentile"]
                    self.assertGreaterEqual(percentile, 100 * 15.5 / 41)
                    self.assertLessEqual(percentile, 100 * 25.5 / 41)
                    ranks.add(percentile)
            self.assertEqual(len(ranks), 1)

    def test_reference_scores_without_variation_give_no_position(self) -> None:
        position = reference_distribution.ancestry_adjusted_position(
            person_score=1.0,
            person_coordinates=np.asarray([0.0, 0.0]),
            reference_scores=np.full(800, 2.5),
            reference_coordinates=self.coordinates,
        )

        self.assertIsNone(position)


class DevelopmentPopulationDistanceTests(unittest.TestCase):
    def setUp(self) -> None:
        rng = np.random.default_rng(5)
        self.labels = ["EUR"] * 100 + ["AFR"] * 100 + ["EAS"] * 100
        centers = {"EUR": (0.0, 0.0), "AFR": (30.0, 0.0), "EAS": (0.0, 20.0)}
        self.coordinates = np.vstack([rng.normal(centers[label], 1.0, size=(1, 2)) for label in self.labels])

    def _distance(self, manifest: dict, person: tuple[float, float]) -> dict:
        return reference_distribution.development_population_distance(
            manifest,
            person_coordinates=np.asarray(person),
            reference_coordinates=self.coordinates,
            reference_labels=self.labels,
        )

    @staticmethod
    def _manifest(development: list[dict], training: list[dict] | None = None) -> dict:
        return {
            "pgs_catalog_metadata": {
                "ancestry_distribution": {"development": development, "training": training or [], "evaluation": []}
            }
        }

    def test_person_inside_the_development_group_is_at_typical_distance(self) -> None:
        manifest = self._manifest([{"ancestry_broad": "European", "sample_number": 50000}])

        result = self._distance(manifest, (0.5, -0.5))

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["development_reference_groups"], [{"label": "EUR", "sample_share": 1.0}])
        self.assertLess(result["relative_distance"], 1.5)
        self.assertLess(result["development_reference_samples_closer_fraction"], 0.9)
        by_group = {item["label"]: item["median_relative_distance"] for item in result["reference_group_relative_distances"]}
        self.assertAlmostEqual(by_group["EUR"], 1.0, places=6)
        self.assertGreater(by_group["AFR"], by_group["EAS"])

    def test_person_far_from_the_development_group_is_farther_than_every_development_sample(self) -> None:
        manifest = self._manifest([{"ancestry_broad": "European", "sample_number": 50000}])

        result = self._distance(manifest, (30.0, 0.0))

        self.assertGreater(result["relative_distance"], 10.0)
        self.assertEqual(result["development_reference_samples_closer_fraction"], 1.0)

    def test_mixed_development_samples_are_weighted_by_sample_number(self) -> None:
        manifest = self._manifest(
            [{"ancestry_broad": "European", "sample_number": 3000}],
            training=[
                {"ancestry_broad": "African American or Afro-Caribbean", "sample_number": 1000},
                {"ancestry_broad": "Oceanian", "sample_number": 1000},
            ],
        )

        result = self._distance(manifest, (0.0, 0.0))

        self.assertEqual(
            result["development_reference_groups"],
            [{"label": "AFR", "sample_share": 0.25}, {"label": "EUR", "sample_share": 0.75}],
        )
        self.assertAlmostEqual(result["represented_development_sample_fraction"], 0.8)
        self.assertEqual(
            [(item["stage"], item.get("reference_group")) for item in result["development_samples"]],
            [("variant_association_gwas", "EUR"), ("score_training", "AFR"), ("score_training", None)],
        )

    def test_incomplete_counts_cannot_define_sample_weights(self):
        for count in (None, 0, -1, "unknown", 1.25, float("nan"), float("inf"), True):
            with self.subTest(count=count):
                result = self._distance(self._manifest([
                    {"ancestry_broad": "European", "sample_number": count},
                    {"ancestry_broad": "East Asian"},
                    {"ancestry_broad": "Oceanian", "sample_number": 1},
                ]), (0, 0))
                self.assertEqual(result["status"], "incomplete_development_sample_counts")
                self.assertIsNone(result["development_samples"][0]["sample_number"])

    def test_unlabelled_samples_remain_in_the_population_denominator(self):
        result = self._distance(self._manifest([
            {"ancestry_broad": "European", "sample_number": "50"}, {"sample_number": 150},
        ]), (0, 0))
        self.assertEqual(result["represented_development_sample_fraction"], 0.25)

    def test_missing_or_unrepresented_development_ancestry_is_stated(self) -> None:
        not_reported = self._distance({}, (0.0, 0.0))
        not_represented = self._distance(
            self._manifest([{"ancestry_broad": "Greater Middle Eastern (Middle Eastern, North African or Persian)", "sample_number": 900}]),
            (0.0, 0.0),
        )

        self.assertEqual(not_reported, {"status": "development_ancestry_not_reported"})
        self.assertEqual(not_represented["status"], "development_ancestry_not_represented_in_reference_panel")
        self.assertEqual(not_represented["development_samples"][0]["sample_number"], 900)


class PolygenicScoreReferenceDistributionTests(PolygenicScoreTestBase):
    """prs.calculate_score end to end on a fixture genome, a fixture ancestry panel and a fixture genotype panel."""

    def setUp(self) -> None:
        super().setUp()
        self.world = prs_reference.ReferenceWorld(Path(self._home_tmp.name) / "world")
        panel = self.world.use_local_reference_panel()
        panel.start()
        self.addCleanup(panel.stop)
        scoring_file = self.world.write_scoring_file()
        imported = call_operation("prs.import_scoring_file", {"pgs_id": PGS_ID, "scoring_file": str(scoring_file)})
        self.score_dir = imported["score_cache"]["score_dir"]

    def _calculate(self, **overrides) -> dict:
        return call_operation("prs.calculate_score", {
            "pgs_id": PGS_ID, "min_score_variants": 5, "min_compared_variants": 5, **overrides
        })

    def _use_person(self, name: str = "person.vcf", **kwargs: object) -> None:
        self._select_approved_agi(self.world.write_person_vcf(name, **kwargs))

    def _ready(self, *, like_group: str = "EUR") -> dict:
        prs_reference.set_development_ancestry(
            self.score_dir, development=[{"ancestry_broad": "European", "sample_number": 20000}]
        )
        self.world.install_ancestry_panel()
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self._use_person(f"person_{like_group}.vcf", like_group=like_group)
        return self._calculate()

    def _replace_weights(self, change):
        path = self.world.write_scoring_file()
        lines = path.read_text().splitlines()
        for i, line in enumerate(lines):
            if line.startswith(("1\t", "2\t", "X\t")):
                row, weight = line.rsplit("\t", 1)
                pos = int(row.split("\t")[1])
                lines[i] = f"{row}\t{change(pos, float(weight))}"
        path.write_text("\n".join(lines) + "\n")
        result = call_operation("prs.import_scoring_file", {
            "pgs_id": PGS_ID, "scoring_file": str(path), "force": True,
        })
        self.assertEqual(result["status"], "completed")

    def test_constant_nearest_group_does_not_supply_a_rank(self):
        self.world.score_genotypes[0, :40] = 1
        self.world.write_reference_panel_files()
        self._replace_weights(lambda pos, _: 0.11 if pos == 100 else 0)
        reference = self._ready()["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "completed")
        self.assertIsNone(reference.get("nearest_reference_group"))

    def test_shared_constant_weight_changes_only_the_reported_sums(self):
        self.world.score_genotypes[0, :] = 2
        self.world.write_reference_panel_files()
        self._replace_weights(lambda pos, w: 0 if pos == 100 else round(20 * w))
        baseline = self._ready()["score_result"]["reference_distribution"]
        for offset in (2**38, -(2**60)):
            self._replace_weights(lambda pos, w: offset if pos == 100 else round(20 * w))
            current = self._calculate()["score_result"]["reference_distribution"]
            self.assertEqual(current["status"], "completed")
            self.assertEqual(current["compared_variants"]["person_score"],
                             baseline["compared_variants"]["person_score"] + 2 * offset)
            for key in ("z_score", "percentile", "nearest_reference_group"):
                self.assertEqual(current[key], baseline[key])

    def test_complementary_dosages_translate_all_scores_equally(self):
        # The two dosages sum to two for the person and every reference sample.
        self.world.score_genotypes[2] = 2 - self.world.score_genotypes[0]
        self.world.write_reference_panel_files()
        for offset in (0, 2**38, -(2**60)):
            self._replace_weights(lambda pos, w: offset if pos in (100, 300) else round(20 * w))
            result = self._ready() if offset == 0 else self._calculate()
            current = result["score_result"]["reference_distribution"]
            self.assertEqual(current["status"], "completed")
            if offset == 0:
                baseline = current
            self.assertEqual(current["compared_variants"]["person_score"],
                             baseline["compared_variants"]["person_score"] + 2 * offset)
            for key in ("z_score", "percentile", "nearest_reference_group"):
                self.assertEqual(current[key], baseline[key])

    def test_offset_shared_only_in_the_nearest_group_preserves_its_rank(self):
        self.world.score_genotypes[0, 40:80] = 2
        self.world.write_reference_panel_files()
        self._replace_weights(lambda pos, w: 0 if pos == 100 else round(20 * w))
        baseline = self._ready(like_group="AFR")["score_result"]["reference_distribution"]
        self.assertEqual(baseline["nearest_reference_group"]["label"], "AFR")
        self._replace_weights(lambda pos, w: 2**60 if pos == 100 else round(20 * w))
        current = self._calculate()["score_result"]["reference_distribution"]
        self.assertEqual(current["nearest_reference_group"], baseline["nearest_reference_group"])

    def test_standardization_overflow_preserves_the_raw_score(self):
        self.world.score_genotypes[0] = 0
        self.world.write_reference_panel_files()
        self._replace_weights(lambda pos, _: {100: 8e307, 300: 1}.get(pos, 0))
        with np.errstate(over="raise", invalid="raise"):
            result = self._ready()["score_result"]
        self.assertEqual(result["raw_weighted_score"], 1.6e308)
        self.assertEqual(result["reference_distribution"]["status"], "score_arithmetic_overflow")

    def test_reference_ranks_are_independent_of_score_units(self):
        ordinary = self._ready()["score_result"]
        baseline = ordinary["reference_distribution"]
        for exponent in (-80, 80, 1018):
            with self.subTest(exponent=exponent), np.errstate(over="raise", invalid="raise"):
                self._replace_weights(lambda _, weight: math.ldexp(weight, exponent))
                scaled = self._calculate()["score_result"]
                self.assertEqual(scaled["raw_weighted_score"], math.ldexp(ordinary["raw_weighted_score"], exponent))
                current = scaled["reference_distribution"]
                self.assertEqual(current["status"], "completed")
                self.assertEqual(
                    current["compared_variants"]["person_score"],
                    math.ldexp(baseline["compared_variants"]["person_score"], exponent),
                )
                for key in ("z_score", "percentile"):
                    self.assertAlmostEqual(current[key], baseline[key])
                    self.assertAlmostEqual(current["nearest_reference_group"][key], baseline["nearest_reference_group"][key])

    def _tied_panel(self, *, near_ties=False):
        self.world.install_ancestry_panel()
        for i, (_, _, _, alt, effect, *_) in enumerate(prs_reference.SCORE_VARIANTS):
            dosage = np.array(([0] * 10 + [1] * 20 + [2] * 10) * 3)
            if near_ties and i == 0:
                dosage.reshape(3, 40)[:, 10:15] = 0
            self.world.score_genotypes[i] = dosage if effect == alt else 2 - dosage
        self.world.write_reference_panel_files()
        with mock.patch.dict(prs_reference.PERSON_ALT_COUNTS, dict.fromkeys(prs_reference.PERSON_ALT_COUNTS, 1)):
            self._use_person()

    def _group_position(self, weights, *, reverse=False):
        score = self.world.write_scoring_file()
        lines = score.read_text().splitlines()
        rows = [row.rsplit("\t", 1)[0] + f"\t{w}" for row, w in zip(lines[4:-2], weights, strict=True)]
        score.write_text("\n".join(lines[:4] + (rows[::-1] if reverse else rows)) + "\n")
        imported = call_operation("prs.import_scoring_file", {
            "pgs_id": PGS_ID, "scoring_file": str(score), "force": True,
        })
        self.assertEqual(imported["status"], "completed")
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        reference = self._calculate(skip_ambiguous_palindromic=False)["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "completed", reference)
        return reference["nearest_reference_group"]

    def test_identical_genotypes_tie_at_each_scale_and_term_order(self):
        self._tied_panel()
        for divisor in (1, 10, 1000):
            for reverse in (False, True):
                with self.subTest(divisor=divisor, reverse=reverse):
                    group = self._group_position([w / divisor for w in (3, 8, 5, 3, 4, 7, 5, 4)], reverse=reverse)
                    self.assertEqual(group["reference_sample_count"], 40)
                    self.assertAlmostEqual(group["z_score"], 0.0)
                    self.assertEqual(group["percentile"], 50.0)

    def test_distinct_scores_near_the_tie_stay_ordered(self):
        self._tied_panel(near_ties=True)
        group = self._group_position([1e-13, 0.8, 0.5, 0.3, 0.4, 0.7, 0.5, 0.4])
        self.assertEqual(group["percentile"], 100 * (15 + 15 / 2 + 0.5) / 41)

    def test_reference_dosage_can_exceed_the_sample_dosage(self):
        # The sample has zero copies at 300, while some panel members have two.
        self._replace_weights(lambda pos, _: 1.0 if pos == 300 else 0.0)
        baseline = self._ready()["score_result"]["reference_distribution"]
        self._replace_weights(lambda pos, _: 1e308 if pos == 300 else 0.0)
        with np.errstate(over="raise", invalid="raise"):
            current = self._calculate()["score_result"]["reference_distribution"]
        self.assertEqual(current["status"], "completed")
        self.assertAlmostEqual(current["z_score"], baseline["z_score"])
        self.assertEqual(current["percentile"], baseline["percentile"])

    def test_overflow_in_only_the_compared_terms_keeps_the_full_score(self):
        # The term at 900 offsets the two largest contributions but has no panel genotype.
        weights = {100: 8e307, 200: 3e307, 900: -3e307}
        self._replace_weights(lambda pos, weight: weights.get(pos, weight))
        result = self._ready()["score_result"]
        self.assertEqual(result["raw_weighted_score"], 1.6e308)
        self.assertEqual(result["reference_distribution"]["status"], "score_arithmetic_overflow")

    def test_a_large_weight_at_zero_dosage_preserves_variation_at_other_sites(self):
        # Both the person and every comparator have zero copies at position 300.
        self.world.score_genotypes[2, :] = 0
        self.world.write_reference_panel_files()
        baseline = self._ready()["score_result"]["reference_distribution"]
        self._replace_weights(lambda pos, weight: 1e308 if pos == 300 else weight)
        current = self._calculate()["score_result"]["reference_distribution"]
        self.assertEqual(current["status"], "completed")
        self.assertEqual(current["percentile"], baseline["percentile"])
        self.assertEqual(current["z_score"], baseline["z_score"])

    def test_third_allele_removes_the_term_from_both_sides_of_the_comparison(self):
        genotypes = ["0/0", "0/1", "1/1", "0/2", "1/2", "2/2"] * (len(self.world.samples) // 6)
        self.world.replace_panel_sites({200: [("T,A", genotypes)]})
        result = self._ready()["score_result"]
        self.assertAlmostEqual(result["raw_weighted_score"], 2.45)
        reference = result["reference_distribution"]
        self.assertEqual(reference["status"], "completed")
        self.assertEqual(reference["compared_variants"]["count"], 7)
        self.assertAlmostEqual(reference["compared_variants"]["person_score"], 1.15)
        # Position 200 has unit weight and the effect is REF.
        scores = self.world.expected_reference_scores() - (2 - self.world.score_genotypes[1])
        group_scores = scores[self.world.group_index == 0]
        self.assertAlmostEqual(reference["nearest_reference_group"]["percentile"], _rank_percentile(1.15, group_scores))
        strict = self._calculate(min_compared_variants=8)["score_result"]
        self.assertEqual(strict["reference_distribution"]["status"], "insufficient_compared_variants")

    def test_score_is_placed_among_reference_samples_scored_on_the_same_variants(self) -> None:
        result = self._ready()

        self.assertEqual(result["status"], "completed")
        self.assertAlmostEqual(result["score_result"]["raw_weighted_score"], 2.45)
        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "completed")
        self.assertEqual(reference["coverage_state"], "data_returned")
        self.assertEqual(
            reference["adjustment"],
            {
                "method": "regression_of_reference_score_mean_and_variance_on_ancestry_principal_components",
                "principal_component_count": 2,
                "reference_sample_count": 120,
            },
        )
        # Nine variants matched in the genome; the eight the panel also holds are the ones compared.
        self.assertEqual(reference["compared_variants"]["count"], 8)
        self.assertAlmostEqual(reference["compared_variants"]["fraction_of_score_variants"], 0.8)
        self.assertEqual(reference["compared_variants"]["matched_in_genome_not_in_reference_panel_count"], 1)
        self.assertAlmostEqual(reference["compared_variants"]["person_score"], self.world.expected_person_score())
        self.assertEqual(reference["reference_panel"]["library"], "1000g-30x-phased-genotypes")
        self.assertEqual(reference["reference_panel"]["sample_count"], 120)
        self.assertEqual(reference["ancestry_placement"]["library"], "ancestry-1000g-30x-grch38")
        self.assertEqual(reference["ancestry_placement"]["usable_marker_fraction"], 1.0)

        # The nearest-group reading is an independent rank among that group's generated scores.
        group_scores = self.world.expected_reference_scores()[self.world.group_index == 0]
        nearest = reference["nearest_reference_group"]
        self.assertEqual(nearest["label"], "EUR")
        self.assertEqual(nearest["reference_sample_count"], 40)
        self.assertAlmostEqual(
            nearest["percentile"], _rank_percentile(self.world.expected_person_score(), group_scores)
        )
        self.assertAlmostEqual(
            nearest["z_score"],
            (self.world.expected_person_score() - group_scores.mean()) / group_scores.std(),
        )
        # With well-separated groups the continuous adjustment agrees with the nearest-group reading.
        self.assertAlmostEqual(reference["z_score"], nearest["z_score"], delta=0.5)
        self.assertGreater(reference["percentile"], 0.0)
        self.assertLess(reference["percentile"], 100.0)

    def test_reference_controls_rescore_one_cached_panel_without_changing_raw_score(self) -> None:
        baseline = self._ready()["score_result"]

        def compare(**overrides):
            score = self._calculate(**overrides)["score_result"]
            self.assertEqual(score["raw_weighted_score"], baseline["raw_weighted_score"])
            return score["reference_distribution"]

        self.assertEqual(compare(min_compared_variants=9)["status"], "insufficient_compared_variants")
        strict = compare(min_reference_samples=121)
        self.assertEqual(strict["status"], "insufficient_reference_samples")
        self.assertEqual(strict["minimum_reference_sample_count"], 121)
        subgroup = compare(min_reference_group_samples=41)
        self.assertEqual(subgroup["status"], "completed")
        self.assertEqual(subgroup["nearest_reference_group"]["status"], "insufficient_reference_group_samples")
        self.assertEqual(subgroup["nearest_reference_group"]["reference_sample_count"], 40)
        reduced = compare(reference_samples_per_component=61)
        self.assertEqual(reduced["adjustment"]["principal_component_count"], 1)
        self.assertEqual(compare(reference_samples_per_component=121)["status"], "insufficient_reference_samples")
        self.assertEqual(compare(), baseline["reference_distribution"])

    def test_completed_envelope_carries_the_percentile_and_its_limits(self) -> None:
        result = self._ready()

        envelope = result["evidence_envelope"]
        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(envelope["finding_state"], "evidence_present")
        self.assertEqual(envelope["answer_readiness"], "scoped_answer_only")
        self.assertEqual(envelope["guidance"], ["prs_reference_percentile:do_not_infer_absolute_risk_or_clinical_category"])
        self.assertEqual(envelope["observations"]["percentile"], reference["percentile"])
        self.assertEqual(envelope["observations"]["compared_variant_fraction"], 0.8)
        self.assertEqual(
            envelope["observations"]["development_population_relative_distance"],
            reference["development_population_distance"]["relative_distance"],
        )
        self.assertEqual(
            [item["library"] for item in envelope["coverage"]["libraries"]],
            [PGS_ID, f"prs-reference-genotypes:{PGS_ID}", "ancestry-1000g-30x-grch38"],
        )
        self.assertIn("not a probability of disease", result["interpretation"]["claim_boundary"])

    def test_same_genotypes_read_against_the_persons_own_ancestry(self) -> None:
        european = self._ready(like_group="EUR")["score_result"]["reference_distribution"]
        self._use_person("person_AFR_second.vcf", like_group="AFR")
        african = self._calculate()["score_result"]["reference_distribution"]

        scores = self.world.expected_reference_scores()
        self.assertEqual(european["compared_variants"]["person_score"], african["compared_variants"]["person_score"])
        self.assertEqual(african["nearest_reference_group"]["label"], "AFR")
        # The reference groups differ in mean score, so the same score sits at a different place in each.
        self.assertGreater(scores[self.world.group_index == 1].mean(), scores[self.world.group_index == 0].mean() + 0.5)
        self.assertLess(african["z_score"], european["z_score"] - 0.3)
        self.assertLess(african["percentile"], european["percentile"])

    def test_distance_from_development_population_is_reported_beside_the_percentile(self) -> None:
        european = self._ready(like_group="EUR")["score_result"]["reference_distribution"]["development_population_distance"]
        self._use_person("person_AFR_second.vcf", like_group="AFR")
        african = self._calculate()["score_result"]["reference_distribution"][
            "development_population_distance"
        ]

        self.assertEqual(european["status"], "completed")
        self.assertEqual(european["development_reference_groups"], [{"label": "EUR", "sample_share": 1.0}])
        self.assertEqual(european["development_samples"][0]["ancestry_broad"], "European")
        self.assertLess(european["relative_distance"], 1.5)
        self.assertGreater(african["relative_distance"], 2.0)
        self.assertEqual(african["development_reference_samples_closer_fraction"], 1.0)

    def test_score_without_development_ancestry_still_gets_a_percentile_and_says_so(self) -> None:
        self.world.install_ancestry_panel()
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self._use_person()

        reference = self._calculate()["score_result"]["reference_distribution"]

        self.assertEqual(reference["status"], "completed")
        self.assertEqual(reference["development_population_distance"], {"status": "development_ancestry_not_reported"})

    def test_disjoint_reference_samples_preserve_the_raw_score(self) -> None:
        # The genotype VCFs are already written. Give the PCA panel disjoint IDs.
        for sample in self.world.samples:
            sample["sample_id"] = f"other_{sample['sample_id']}"
        result = self._ready()

        self.assertEqual(result["status"], "completed")
        self.assertAlmostEqual(result["score_result"]["raw_weighted_score"], 2.45)
        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "insufficient_reference_samples")
        self.assertEqual(reference["reference_sample_count"], 0)
        self.assertEqual(reference["reference_panel"]["sample_count"], 120)
        self.assertEqual(result["evidence_envelope"]["guidance"], ["prs_raw_score_only:do_not_state_percentile_or_risk"])

    def test_panel_components_and_rows_align_by_name(self) -> None:
        reference = self._ready()["score_result"]["reference_distribution"]
        projection = call_operation("ancestry.project_pca", {})
        paths = reference_panels.panel_paths()
        for table in ("pca_loadings", "reference_scores"):
            with self.subTest(table=table):
                path = paths[table]
                lines = path.read_text().splitlines()
                columns = []
                for line in [lines[0], *reversed(lines[1:])]:
                    row = line.split("\t")
                    columns.append("\t".join([*row[:-2], row[-1], row[-2]]))
                path.write_text("\n".join(columns) + "\n")
                current = call_operation("ancestry.project_pca", {})
                self.assertEqual(current["pca_projection"], projection["pca_projection"])
                self.assertEqual(self._calculate()["score_result"]["reference_distribution"], reference)
                path.write_text("\n".join(lines) + "\n")

    def test_truncated_marker_table_requires_repair_and_preserves_raw_score(self) -> None:
        baseline = self._ready()["score_result"]
        path = reference_panels.panel_paths()["markers"]
        path.write_text("\n".join(path.read_text().splitlines()[:3]) + "\n")
        result = self._calculate()
        score = result["score_result"]
        self.assertEqual(score["raw_weighted_score"], baseline["raw_weighted_score"])
        reference = score["reference_distribution"]
        self.assertEqual(reference["status"], "ancestry_placement_unavailable")
        self.assertEqual(reference["ancestry_placement"]["status"], "invalid_reference_panel")
        self.assertNotIn("percentile", reference)
        self.assertEqual(result["next_actions"][0]["library"], "ancestry-1000g-30x-grch38")
        self.assertIn("--force", result["next_actions"][0]["install_command"])
        self.assertEqual(result["next_actions"][1]["operation"], "prs.calculate_score")

    def test_panel_summary_describes_the_genotypes_read_even_after_replacement(self):
        baseline = self._ready()["score_result"]["reference_distribution"]
        manifest = panel_genotypes.cache_dir(PGS_ID, "GRCh38") / panel_genotypes.MANIFEST_NAME
        load = panel_genotypes.load_dosages

        def replace_after_read(**kwargs):
            result = load(**kwargs)
            manifest.write_text('{"complete": false}')
            return result

        with mock.patch.object(panel_genotypes, "load_dosages", side_effect=replace_after_read):
            reference = self._calculate()["score_result"]["reference_distribution"]
        self.assertEqual(reference, baseline)
        next_score = self._calculate()["score_result"]["reference_distribution"]
        self.assertEqual(next_score["status"], "requires_reference_genotypes")
        self.assertEqual(next_score["missing_library"]["status"], "stale")

    def test_damaged_reference_cache_requires_reimport_before_comparison(self) -> None:
        baseline = self._ready()["score_result"]
        directory = panel_genotypes.cache_dir(PGS_ID, "GRCh38")
        database = directory / panel_genotypes.GENOTYPES_DB_NAME
        saved = database.read_bytes()
        dosage = "update variants set dosages=? where variant_index=0"
        for name, query, params in (
            ("substituted genotypes", dosage, (bytes(120),)),
            ("renamed sample", "update samples set sample_id=? where sample_index=0", ("OTHER",)),
            ("changed allele", "update variants set alt='T' where variant_index=0", ()),
            ("missing code", dosage, (bytes([255]) + bytes(119),)),
            ("out of range", dosage, (bytes(119) + b"\x03",)),
            ("short", dosage, (bytes(119),)),
            ("long", dosage, (bytes(121),)),
            ("null", dosage, (None,)),
            ("missing variant", "delete from variants where variant_index=0", ()),
            ("missing sample", "delete from samples where sample_index=0", ()),
            ("duplicate sample", "update samples set sample_id=? where sample_index=0", (self.world.sample_ids[1],)),
        ):
            with self.subTest(name=name):
                database.write_bytes(saved)
                with connect_sqlite(database) as db:
                    db.execute(query, params)
                result = self._calculate()
                score = result["score_result"]
                self.assertEqual(score["raw_weighted_score"], baseline["raw_weighted_score"])
                reference = score["reference_distribution"]
                self.assertEqual(reference["status"], "requires_reference_genotypes")
                self.assertEqual(reference["missing_library"]["status"], "stale")
                self.assertNotIn("percentile", reference)
                with self.assertRaises(ValueError):
                    panel_genotypes.load_dosages(score_id=PGS_ID, genome_build="GRCh38", variant_indexes=[0])
                action = result["next_actions"][0]
                self.assertEqual(action["operation"], "prs.import_reference_genotypes")
                self.assertEqual(call_operation(action["operation"], action["params"])["status"], "completed")
                repaired = self._calculate()["score_result"]["reference_distribution"]
                self.assertEqual(repaired["percentile"], baseline["reference_distribution"]["percentile"])
                self.assertEqual(repaired["nearest_reference_group"], baseline["reference_distribution"]["nearest_reference_group"])

    def test_missing_reference_genotypes_ask_before_any_percentile(self) -> None:
        self.world.install_ancestry_panel()
        self._use_person()

        result = self._calculate()

        self.assertEqual(result["status"], "completed")
        self.assertAlmostEqual(result["score_result"]["raw_weighted_score"], 2.45)
        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "requires_reference_genotypes")
        self.assertEqual(reference["missing_library"]["library"], f"prs-reference-genotypes:{PGS_ID}")
        self.assertEqual(reference["missing_library"]["status"], "not_installed")
        self.assertIn("prs.import_reference_genotypes", result["ask_user"]["install_command"])
        self.assertEqual(result["next_actions"][0]["operation"], "prs.import_reference_genotypes")
        self.assertEqual(result["next_actions"][0]["params"], {"pgs_id": PGS_ID, "genome_build": "GRCh38"})
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["guidance"], ["prs_reference_genotypes_missing:ask_user_to_import_before_stating_percentile"])
        self.assertEqual(envelope["coverage"]["libraries"][-1]["state"], "missing")
        self.assertEqual(envelope["observations"]["reference_distribution_status"], "requires_reference_genotypes")

    def test_missing_ancestry_panel_is_a_library_install_request(self) -> None:
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self._use_person()

        result = self._calculate()

        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "requires_library_install")
        self.assertEqual(reference["missing_library"]["library"], "ancestry-1000g-30x-grch38")
        self.assertIn("ancestry-1000g-30x-grch38", result["ask_user"]["install_command"])
        self.assertEqual(result["next_actions"][0], {
            "action": "install_library",
            "library": "ancestry-1000g-30x-grch38",
            "install_command": reference["missing_library"]["install_command"],
        })
        self.assertEqual(
            result["evidence_envelope"]["guidance"],
            ["prs_ancestry_panel_missing:ask_user_to_install_before_stating_percentile"],
        )

    def test_genome_source_without_reference_calls_gets_no_percentile(self) -> None:
        self.world.install_ancestry_panel()
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self._use_person("variants_only.vcf", reference_calls=False)

        result = self._calculate()

        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(
            reference,
            {
                "status": "not_comparable_genotype_source_omits_reference_calls",
                "matched_variant_count": 6,
                "variants_without_a_record_count": 4,
            },
        )
        self.assertEqual(
            result["evidence_envelope"]["guidance"],
            ["prs_genotype_source_omits_reference_calls:do_not_state_percentile_or_risk"],
        )
        self.assertEqual(result["next_actions"][0], {"action": "use_genotype_source_with_reference_calls"})

    def test_incompatible_score_ploidy_retains_raw_values_without_ranking(self):
        self.world.install_ancestry_panel()
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        for i, gt in enumerate(("1", "1/1/1")):
            with self.subTest(gt=gt):
                self._use_person(f"score{i}.vcf", genotype_overrides={("1", 100): gt})
                result = self._calculate()
                score = result["score_result"]
                self.assertEqual(result["status"], "completed")
                self.assertAlmostEqual(score["raw_weighted_score"], 1.95 + i)
                self.assertEqual(score["unresolved_contribution_bounds"]["status"], "outside_diploid_autosomal_scope")
                reference = score["reference_distribution"]
                self.assertEqual(reference["status"], "outside_diploid_autosomal_scope")
                self.assertEqual(reference["non_diploid_term_count"], 1)
                self.assertIsNone(reference.get("percentile"))
                self.assertEqual(result["evidence_envelope"]["guidance"], [
                    "prs_raw_score_only:do_not_state_percentile_or_risk"
                ])

    def test_out_of_scope_terms_do_not_prompt_for_an_ancestry_panel(self) -> None:
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self._use_person("incompatible.vcf", genotype_overrides={("1", 100): "1", ("3", 1000): "1"})
        for installed in (False, True):
            with self.subTest(installed=installed):
                if installed:
                    self.world.install_ancestry_panel()
                result = self._calculate()
                status = result["score_result"]["reference_distribution"]["status"]
                self.assertEqual(status, "outside_diploid_autosomal_scope")
                self.assertNotIn("ask_user", result)

    def test_compared_term_must_remain_autosomal_on_the_sample_build(self) -> None:
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self.world.install_ancestry_panel(genome_build="GRCh37")
        self.addCleanup(get_liftover.cache_clear)
        path = chain_file_path("38", "37")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(
            b"chain 10 chr1 100000 + 0 100 chrX 100000 + 0 100 1\n100\n\n"
            b"chain 10 chr1 100000 + 100 100000 chr1 100000 + 100 100000 2\n99900\n\n"
            b"chain 10 chr2 100000 + 0 100000 chr2 100000 + 0 100000 3\n100000\n\n"
        ))
        rows = self.world.write_person_vcf("person.vcf").read_text().splitlines()
        site = next(line for line in rows if line.startswith("1\t100\t"))
        rows.remove(site)
        for index, genotype in enumerate(("0/1", "1", "1/1/1")):
            with self.subTest(genotype=genotype):
                vcf = self.world.directory / f"mapped-{index}.vcf"
                moved = "X" + site[1:].rsplit("\t", 1)[0] + "\t" + genotype
                vcf.write_text("\n".join([*rows, moved]) + "\n")
                create_active_genome_index(vcf, parallel_workers=1, reuse_existing=False)
                self._select_approved_agi(vcf, genome_build="GRCh37")
                result = self._calculate(genome_build="GRCh37", skip_ambiguous_palindromic=False)
                score = result["score_result"]
                self.assertAlmostEqual(score["raw_weighted_score"], 1.45 + 0.5 * genotype.count("1"))
                reference = score["reference_distribution"]
                self.assertEqual(reference["status"], "outside_diploid_autosomal_scope")
                self.assertEqual(reference["non_autosomal_term_count"], 1)
                self.assertNotIn("percentile", reference)
                self.assertEqual(result["evidence_envelope"]["guidance"], ["prs_raw_score_only:do_not_state_percentile_or_risk"])

    def test_incompatible_ancestry_ploidy_blocks_projection_and_adjustment(self):
        self.world.install_ancestry_panel()
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        for i, gt in enumerate(("1", "0/0/1")):
            with self.subTest(gt=gt):
                self._use_person(f"ancestry{i}.vcf", genotype_overrides={("3", 1000): gt})
                for operation in ("ancestry.check_sample_overlap", "ancestry.project_pca", "ancestry.estimate_population_context"):
                    result = call_operation(operation, {})
                    self.assertEqual(result["status"], "outside_diploid_autosomal_scope")
                    self.assertFalse(result["sample_qc"]["projection_allowed"])
                    self.assertEqual(result["sample_qc"]["missing_marker_reasons"], {"unsupported_ploidy": 1})
                    self.assertIsNone(result.get("pca_projection"))
                    self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")
                reference = self._calculate()["score_result"]["reference_distribution"]
                self.assertEqual(reference["status"], "ancestry_placement_unavailable")
                self.assertEqual(reference["ancestry_placement"]["status"], "outside_diploid_autosomal_scope")

    def test_high_overlap_that_loses_a_component_blocks_projection_and_adjustment(self) -> None:
        # Only the final marker distinguishes groups 1 and 2. Omitting it
        # leaves 23/24 markers yet only one independent loading direction.
        self.world.marker_genotypes[:-1] = (self.world.group_index == 0) * 2
        self.world.marker_genotypes[-1] = (self.world.group_index == 1) * 2
        self.world.install_ancestry_panel()
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self._use_person("partial.vcf", ancestry_marker_count=23)

        qc = call_operation("ancestry.check_sample_overlap", {})["sample_qc"]
        self.assertAlmostEqual(qc["overlap_fraction"], 23 / 24)
        self.assertEqual(qc["marker_overlap_quality"], "high")
        self.assertFalse(qc["projection_allowed"])
        self.assertEqual(qc["projection_rank"], 1)
        for operation in ("ancestry.project_pca", "ancestry.estimate_population_context"):
            result = call_operation(operation, {})
            self.assertEqual(result["status"], "insufficient_component_rank")
            self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")

        result = self._calculate()
        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "ancestry_placement_unavailable")
        self.assertEqual(reference["ancestry_placement"]["status"], "insufficient_component_rank")
        self.assertAlmostEqual(result["score_result"]["raw_weighted_score"], 2.45)

        self._use_person("full.vcf")
        full = call_operation("ancestry.project_pca", {})
        self.assertEqual(full["status"], "completed")
        self.assertEqual(len(full["pca_projection"]["component_scores"]), 2)

    def test_too_few_ancestry_markers_block_the_adjustment(self) -> None:
        self.world.install_ancestry_panel()
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self._use_person("few_markers.vcf", ancestry_marker_count=2)

        result = self._calculate()

        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "ancestry_placement_unavailable")
        self.assertEqual(reference["ancestry_placement"]["status"], "insufficient_overlap")
        self.assertAlmostEqual(reference["ancestry_placement"]["usable_marker_fraction"], 2 / 24)
        self.assertEqual(result["next_actions"][0]["operation"], "ancestry.check_sample_overlap")
        self.assertEqual(result["evidence_envelope"]["guidance"], ["prs_raw_score_only:do_not_state_percentile_or_risk"])

    def test_placement_review_uses_the_original_genome_build_and_projection_floor(self) -> None:
        self.world.install_ancestry_panel()
        call_operation("prs.import_reference_genotypes", {"pgs_id": PGS_ID})
        self._use_person("incomplete.vcf", ancestry_marker_count=15)
        settings = {"min_ancestry_overlap": 0.7, "moderate_ancestry_overlap": 0.75, "high_ancestry_overlap": 0.85}
        score = self._calculate(**settings)
        reference = score["score_result"]["reference_distribution"]
        self.assertEqual(reference["ancestry_placement"]["status"], "insufficient_overlap")
        self._use_person("complete.vcf")
        review = score["evidence_envelope"]["next_actions"][0]
        self.assertEqual(review["operation"], "ancestry.check_sample_overlap")
        overlap = call_operation("genomi.invoke", {"tool": review["operation"], "params": review["params"]})
        self.assertEqual(overlap["status"], "insufficient_overlap")
        self.assertEqual(overlap["sample_qc"]["usable_marker_count"], 15)
        self.assertEqual(overlap["sample_qc"]["genome_build"], "GRCh38")
        for key, value in settings.items():
            self.assertEqual(overlap["sample_qc"]["thresholds"][key], value)
        self.assertEqual(overlap["next_actions"][0]["action"], "use_higher_overlap_index")
        self.assertEqual(call_operation(review["operation"])["status"], "completed")

    def test_score_beyond_retrieval_limit_is_out_of_scope_for_a_percentile(self) -> None:
        self.world.install_ancestry_panel()
        self._use_person()

        with mock.patch.object(panel_genotypes, "VARIANT_LIMIT", 5):
            result = self._calculate()

        reference = result["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "outside_reference_retrieval_limit")
        self.assertEqual(reference["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(reference["reference_retrieval_variant_limit"], 5)
        self.assertAlmostEqual(result["score_result"]["raw_weighted_score"], 2.45)
        self.assertEqual(
            result["evidence_envelope"]["guidance"],
            ["out_of_scope_for_input:choose_score_within_reference_retrieval_limit"],
        )

    def test_presented_result_leads_with_the_envelope_and_keeps_the_reference_trace(self) -> None:
        presented = present_result("prs.calculate_score", self._ready())

        self.assertEqual(next(iter(presented)), "headline")
        reference = presented["score_result"]["reference_distribution"]
        self.assertEqual(reference["status"], "completed")
        self.assertEqual(reference["adjustment"]["reference_sample_count"], 120)
        self.assertEqual(reference["development_population_distance"]["status"], "completed")
        self.assertEqual(presented["evidence_envelope"]["observations"]["percentile"], reference["percentile"])


if __name__ == "__main__":
    unittest.main()
