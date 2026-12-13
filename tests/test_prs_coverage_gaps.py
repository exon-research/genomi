"""Check the conditional assay scenarios by re-masking every small subset."""

from itertools import combinations
from math import comb

from genomi.capabilities.prs.call_loss import call_loss_distribution, valid_request
from genomi.operations import call_operation
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase


def _gaps(sites, lost, distance):
    groups = 0
    prev = None
    for i, (chrom, pos, value) in enumerate(sites):
        if value is not None and i not in lost:
            prev = None
        else:
            if not prev or chrom != prev[0] or pos - prev[1] > distance:
                groups += 1
            prev = chrom, pos
    return groups


def _terms(sites):
    matched = []
    unresolved = []
    for chrom, pos, value in reversed(sites):
        if value is None:
            unresolved.append({"chrom": chrom, "pos": pos})
        else:
            matched.append({"chrom": chrom, "pos": pos, "effect_weight": value / 100, "effect_allele_dosage": 1})
    return matched, unresolved


def _condition(change):
    return {"max_distance_bp": 10, "count_change": change}


class GapScenarios(PolygenicScoreTestBase):
    def test_count_every_action_on_both_sides_of_a_gap(self):
        sites = [
            ("1", 10, None),
            ("1", 20, 0),
            ("1", 30, None),
            ("1", 40, 2),
            ("1", 45, -3),
            ("1", 56, 2),
            ("2", 1, -3),
            ("2", 8, None),
        ]
        matched, unresolved = _terms(sites)
        indices = [i for i, (_, _, w) in enumerate(sites) if w is not None]
        before = _gaps(sites, (), 10)
        losses = list(range(1, len(indices) + 1))
        totals = dict.fromkeys(losses, 0)
        for change in range(-len(indices), len(indices) + 1):
            request = {"lost_counts": losses, "thresholds": [0, 0.02], "gap_condition": _condition(change)}
            result = call_loss_distribution(matched, request, unresolved=unresolved)
            self.assertEqual(result["gap_condition"]["initial_gaps"], before)
            for row in result["scenarios"]:
                k = row["lost_count"]
                shifts = [
                    -sum(sites[i][2] for i in lost)
                    for lost in combinations(indices, k)
                    if _gaps(sites, lost, 10) == before + change
                ]
                self.assertEqual(row["subsets"], len(shifts))
                totals[k] += row["subsets"]
                if not shifts:
                    self.assertEqual(row["status"], "no_eligible_subsets")
                    continue
                for tail in row["tails"]:
                    threshold = 100 * tail["threshold"]
                    self.assertEqual(tail["above"], sum(x > threshold for x in shifts))
                    self.assertEqual(tail["below"], sum(x < -threshold for x in shifts))
        self.assertEqual(totals, {k: comb(len(indices), k) for k in losses})

    def test_empty_and_incomplete_scopes(self):
        matched, _ = _terms([("1", 10, 1)])
        request = {"lost_counts": [1], "thresholds": [0], "gap_condition": _condition(0)}
        self.assertEqual(call_loss_distribution(matched, request)["reason"], "incomplete_score_coordinates")
        self.assertEqual(
            call_loss_distribution(matched, request, unresolved=matched)["reason"],
            "multiple_terms_per_score_locus",
        )
        self.assertEqual(
            call_loss_distribution(matched, request, unresolved=[])["scenarios"][0]["status"],
            "no_eligible_subsets",
        )
        for invalid in [None, {}, _condition(True), _condition(0) | {"max_distance_bp": 0}]:
            self.assertFalse(valid_request({**request, "gap_condition": invalid}))

    def test_incomplete_harmonization_does_not_borrow_original_position(self):
        path = self._write_scoring_file()
        path.write_text(
            "hm_chr\thm_pos\tchr_name\tchr_position\teffect_allele\tother_allele\teffect_weight\n"
            "1\t100\t1\t101\tC\tA\t0.1\n"
            "1\t\t1\t200\tG\tT\t0.2\n"
            "1\t0\t1\t300\tG\tA\t0.3\n"
            "\t400\t1\t400\tT\tC\t0.4\n"
        )
        imported = call_operation("prs.import_scoring_file", {"pgs_id": "PGS900001", "scoring_file": str(path)})
        self.assertEqual(imported["score_cache"]["variant_count"], 1)
        self._select_approved_agi(self._write_indexed_vcf("small.vcf"))
        with self._tiny_thresholds():
            result = call_operation(
                "prs.calculate_score",
                {
                    "pgs_id": "PGS900001",
                    "call_loss": {"lost_counts": [1], "thresholds": [0], "gap_condition": _condition(0)},
                },
            )
        self.assertEqual(result["score_result"]["call_loss"]["reason"], "incomplete_score_coordinates")
        self.assertAlmostEqual(result["score_result"]["raw_weighted_score"], 0.2)

    def test_locus_denominators_and_signed_tails(self):
        sites = [("1", 10, -1), ("1", 20, None), ("1", 30, 0), ("1", 31, 3), ("2", 50, -1)]
        for view in [sites, sites[:1]]:
            matched, unresolved = _terms(view)
            indices = [i for i, (_, _, w) in enumerate(view) if w is not None]
            for change in [None, -1, 0, 1, 2]:
                request = {"by_locus": True, "lost_counts": list(range(1, len(indices) + 1)), "thresholds": [0.01]}
                if change is not None:
                    request["gap_condition"] = _condition(change)
                result = call_loss_distribution(matched, request, unresolved=unresolved)
                for scenario in result["scenarios"]:
                    for i in indices:
                        chrom, pos, _ = view[i]
                        row = scenario["by_locus"][f"{chrom}:{pos}"]
                        shifts = [
                            -sum(view[j][2] for j in lost)
                            for lost in combinations(indices, scenario["lost_count"])
                            if i in lost and (change is None or _gaps(view, lost, 10) - _gaps(view, (), 10) == change)
                        ]
                        self.assertEqual(row["subsets"], len(shifts))
                        if not shifts:
                            self.assertEqual(row["status"], "no_eligible_subsets")
                        else:
                            self.assertEqual(row["tails"][0]["above"], sum(x > 1 for x in shifts))
                            self.assertEqual(row["tails"][0]["below"], sum(x < -1 for x in shifts))

    def test_all_loci_delivered_within_the_request_bound(self):
        from genomi.interfaces.presentation import present_result

        matched, _ = _terms([("1", i, 0) for i in range(1, 101)])
        request = {"by_locus": True, "lost_counts": [2], "thresholds": [0]}
        scenario = call_loss_distribution(matched, request)
        result = present_result("prs.calculate_score", {"status": "completed", "score_result": {"call_loss": scenario}})
        rows = result["score_result"]["call_loss"]["scenarios"][0]["by_locus"]
        self.assertEqual({k: v["subsets"] for k, v in rows.items()}, {f"1:{i}": 99 for i in range(1, 101)})
        self.assertFalse(valid_request(dict(request, by_locus=1)))
        request.update(lost_counts=[1, 2], thresholds=list(range(11)))
        self.assertEqual(call_loss_distribution(matched, request)["reason"], "locus_distribution_size_limit")

    def test_dense_chain_has_one_window_per_start(self):
        matched, _ = _terms([("3", p, 1) for p in range(1, 19)])
        request = {"by_locus": True, "lost_counts": [9], "thresholds": [0.08, 0.09], "gap_condition": _condition(1)}
        result = call_loss_distribution(matched, request, unresolved=[])
        row = result["scenarios"][0]
        self.assertEqual(row["subsets"], 10)
        for i in range(1, 19):
            locus = row["by_locus"][f"3:{i}"]
            windows = sum(start <= i < start + 9 for start in range(1, 11))
            self.assertEqual(locus["subsets"], windows)
            self.assertEqual([t["below"] for t in locus["tails"]], [windows, 0])

    def test_large_profile_at_each_genomic_position(self):
        # One missing neighbour per matched locus. Losing any subset extends
        # existing gaps, so fixing a site reduces the remaining population by one.
        sites = [("1", 100 * j + offset, weight) for j in range(140)
                 for offset, weight in [(1, None), (10, (j % 2) * 5001)]]
        matched, unresolved = _terms(sites)
        request = {"by_locus": True, "lost_counts": [8, 9, 10], "thresholds": [0, 50.01, 100.02], "gap_condition": _condition(0)}
        result = call_loss_distribution(matched, request, unresolved=unresolved)
        for s in result["scenarios"]:
            k = s["lost_count"]
            self.assertEqual(s["subsets"], comb(140, k))
            for j in range(140):
                r = s["by_locus"][f"1:{100 * j + 10}"]
                self.assertEqual(r["subsets"], comb(139, k - 1))
                forced = j % 2
                for limit, t in enumerate(r["tails"]):
                    expected = sum(
                        comb(70 - forced, m) * comb(69 + forced, k - 1 - m)
                        for m in range(k) if m + forced > limit
                    )
                    self.assertEqual((t["below"], t["above"]), (expected, 0))

    def test_joint_windows_include_intervening_unresolved_targets(self):
        sites = [("1", 1, None), ("1", 5, 2), ("1", 9, -1), ("1", 15, None), ("1", 19, 2),
                 ("1", 20, 0), ("1", 40, -3), ("2", 1, 2), ("2", 2, 1), ("2", 3, -3)]
        matched, unresolved = _terms(sites)
        indices = [i for i, (_, _, v) in enumerate(sites) if v is not None]
        for change in [-1, 0, 1, 2, 3]:
            request = {"by_locus": True, "window_size": 3, "lost_counts": [5, 3, 4],
                       "thresholds": [0.02], "gap_condition": _condition(change)}
            result = call_loss_distribution(matched, request, unresolved=unresolved)
            for scenario in result["scenarios"]:
                windows = scenario["by_locus"]
                self.assertEqual(set(windows), {"1:5", "1:9", "1:19", "2:1"})
                for start in [0, 1, 2, 5]:
                    window = indices[start:start+3]
                    c, p, _ = sites[window[0]]
                    row = windows[f"{c}:{p}"]
                    self.assertEqual(row["positions"], [sites[i][1] for i in window])
                    shifts = [-sum(sites[i][2] for i in mask)
                              for mask in combinations(indices, scenario["lost_count"])
                              if set(window).issubset(mask) and _gaps(sites, mask, 10) - _gaps(sites, (), 10) == change]
                    self.assertEqual(row["subsets"], len(shifts))
                    if shifts:
                        self.assertEqual(row["tails"][0]["below"], sum(x < -2 for x in shifts))
                        self.assertEqual(row["tails"][0]["above"], sum(x > 2 for x in shifts))
                    else:
                        self.assertEqual(row["status"], "no_eligible_subsets")

    def test_window_scope_and_maximum_width(self):
        matched, _ = _terms([("1", i, 0) for i in range(1, 41)])
        request = {"by_locus": True, "window_size": 32, "lost_counts": [32],
                   "thresholds": [0], "gap_condition": _condition(1)}
        rows = call_loss_distribution(matched, request, unresolved=[])["scenarios"][0]["by_locus"]
        self.assertEqual([r["subsets"] for r in rows.values()], [1] * 9)
        self.assertEqual(rows["1:9"]["positions"], list(range(9, 41)))
        for param in [{"by_locus": False}, {"window_size": True}, {"window_size": 1}]:
            self.assertFalse(valid_request(request | param))
        invalid = call_loss_distribution(matched, dict(request, lost_counts=[3]), unresolved=[])
        self.assertEqual(invalid["reason"], "window_exceeds_loss_count")
