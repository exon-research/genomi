"""Comparison arithmetic for diploid reference panels."""

from fractions import Fraction
from unittest import TestCase

import numpy as np

from genomi.capabilities.prs.reference_scores import ComparisonScores


class ReferenceScoreTests(TestCase):
    def test_full_panel_sums_do_not_wrap_before_cancellation(self):
        weights = [2**60, 1, -(2**60), -3] * 1250
        terms = [{"effect_weight": w, "effect_allele_dosage": 1} for w in weights]
        # Each column stresses a different sign or a small remainder.
        panel = np.tile(np.array([[2, 0, 2], [0, 0, 1], [0, 2, 2], [0, 0, 0]], dtype=np.uint8), (1250, 1))
        scores = ComparisonScores.from_dosages(terms, panel)
        self.assertEqual(scores.panel.tolist(), [1250 * 2**61, -1250 * 2**61, 1250])
        self.assertEqual(scores.person, -2500)

    def test_small_differences_within_large_scores_keep_their_rank(self):
        # Ten members below, ten tied with the person and twenty above.
        terms = [
            {"effect_weight": 2**60, "effect_allele_dosage": 1},
            {"effect_weight": 1, "effect_allele_dosage": 0},
        ]
        panel = np.repeat(np.array([[0, 1, 1, 1], [0, 0, 1, 2]], dtype=np.uint8), 10, axis=1)
        for columns in (panel, panel[:, ::-1]):
            scores = ComparisonScores.from_dosages(terms, columns)
            group = scores.nearest_group_position([{"group_type": "superpopulation", "label": "EUR"}], ["EUR"] * 40)
            self.assertEqual(group["percentile"], 100 * 15.5 / 41)

    def test_extreme_weights_agree_with_exact_fraction_ordering(self):
        weights = [1e308, -0.25, 1e-305, 0.1, 0.3]
        terms = [{"effect_weight": weight, "effect_allele_dosage": 1} for weight in weights]
        dosages = np.random.default_rng(3).integers(0, 3, size=(len(weights), 120), dtype=np.uint8)
        scores = ComparisonScores.from_dosages(terms, dosages)
        exact = [
            sum(Fraction(w) * (int(d) - 1) for w, d in zip(weights, column, strict=True))
            for column in dosages.T
        ]
        np.testing.assert_array_equal(scores.panel < scores.person, [s < 0 for s in exact])
        np.testing.assert_array_equal(scores.panel == scores.person, [s == 0 for s in exact])
        panel, person = scores.scaled()
        self.assertTrue(np.all(np.isfinite(panel)))
        self.assertTrue(np.isfinite(person))
