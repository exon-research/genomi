from genomi.active_genome_index.dosage import dosage_for_variant
from genomi.interfaces.presentation import present_result
from genomi.operations import OperationError, call_operation
from tests.support.capabilities.prs_contract import (
    PolygenicScoreTestBase,
    insert_prs_record,
    memory_prs_index,
    score_variant,
)


class ScoreAccountingTests(PolygenicScoreTestBase):
    def test_incomplete_harmonization_does_not_borrow_original_position(self):
        path = self._write_scoring_file()
        path.write_text(
            "#variants_number=4\n"
            "hm_chr\thm_pos\tchr_name\tchr_position\teffect_allele\tother_allele\teffect_weight\n"
            "1\t100\t1\t101\tC\tA\t0.1\n"
            "1\t\t1\t200\tG\tT\t0.2\n"
            "1\t0\t1\t300\tG\tA\t0.3\n"
            "\t400\t1\t400\tT\tC\t0.4\n"
        )
        imported = call_operation(
            "prs.import_scoring_file",
            {"pgs_id": "PGS900001", "scoring_file": str(path)},
        )
        self.assertEqual(imported["score_cache"]["variant_count"], 1)
        self._select_approved_agi(self._write_indexed_vcf("small.vcf"))
        result = call_operation("prs.calculate_score", {"min_score_variants": 1, "pgs_id": "PGS900001"})
        qc = result["sample_qc"]
        self.assertEqual(result["polygenic_score"]["variant_count"], 4)
        self.assertEqual(qc["score_variant_count"], 4)
        self.assertEqual(qc["unaccounted_variant_count"], 3)
        self.assertFalse(qc["accounting_complete"])
        self.assertAlmostEqual(qc["overlap_fraction"], 0.25)
        self.assertEqual(result["score_result"]["reference_distribution"]["status"], "incomplete_scoring_file")
        blocked = call_operation("prs.calculate_score", {"min_score_variants": 1, "min_score_overlap": 0.5, "pgs_id": "PGS900001"})
        self.assertEqual(blocked["status"], "insufficient_overlap")
        coverage = qc["absolute_weight_coverage"]
        self.assertEqual(coverage["status"], "incomplete_scoring_file")
        self.assertEqual(sum(coverage["skipped"].values()), 3)
        self.assertEqual(
            result["score_result"]["unresolved_contribution_bounds"]["status"],
            "incomplete_scoring_file",
        )
        self.assertAlmostEqual(result["score_result"]["raw_weighted_score"], 0.2)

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
            result = call_operation(
                "prs.import_scoring_file",
                {"pgs_id": "PGS900001", "scoring_file": str(path)},
            )
            self.assertEqual(result["status"], "invalid_scoring_file")

    def test_genotype_indices_are_unsigned(self):
        for gt, status in [
            ("-1/0", "missing"),
            ("00/0", "matched"),
            ("0/1", "matched"),
        ]:
            db = memory_prs_index()
            self.addCleanup(db.close)
            insert_prs_record(db, pos=100, ref="A", alt="C,G", genotype=gt)
            result = dosage_for_variant(
                db, score_variant(pos=100, effect_allele="C", other_allele="A")
            )
            self.assertEqual(result["status"], status)
            if status == "missing":
                self.assertEqual(result["reason"], "unparseable_genotype")
            else:
                self.assertEqual(result["effect_allele_dosage"], int(gt == "0/1"))

    def _load(self, positions=None, *, rows=None):
        path = self._write_scoring_file()
        if rows:
            path.write_text(
                "hm_chr\thm_pos\teffect_allele\tother_allele\teffect_weight\n"
                + "\n".join(rows)
                + "\n"
            )
        result = call_operation(
            "prs.import_scoring_file",
            {"scoring_file": str(path), "pgs_id": "PGS900001"},
        )
        self.assertEqual(result["status"], "completed")
        self._select_approved_agi(
            self._write_indexed_vcf("calls.vcf", include_positions=positions)
        )

    def _audit(self, **params):
        return call_operation(
            "prs.check_score_overlap", {"pgs_id": "PGS900001", **params}
        )

    def test_score_eligibility_and_overlap_bands_use_the_same_criteria_as_audit(self):
        self._load({100, 400})
        baseline = self._audit()
        defaults = {item["parameter"]: item["value"] for item in baseline["defaults_applied"]}
        self.assertEqual(defaults["min_score_variants"], 10)
        self.assertEqual(defaults["min_score_overlap"], 0.1)
        for changes, status, quality in (
            ({"min_score_overlap": 0.51}, "insufficient_overlap", "insufficient"),
            ({"moderate_score_overlap": 0.51}, "low_overlap", "low"),
            ({"high_score_overlap": 0.50}, "score_ready", "high"),
            ({"min_score_overlap": 0.50}, "score_ready", "moderate"),
        ):
            params = {"min_score_variants": 2, **changes}
            audit = self._audit(**params)
            score = call_operation("genomi.invoke", {
                "tool": "prs.calculate_score", "params": {"pgs_id": "PGS900001", **params},
            })
            self.assertEqual(score["sample_qc"], audit["sample_qc"])
            self.assertEqual(audit["status"], status)
            self.assertEqual(audit["sample_qc"]["overlap_quality"], quality)
            self.assertEqual(score["score_result"] is not None, status != "insufficient_overlap")
        self.assertEqual(self._audit()["sample_qc"], baseline["sample_qc"])

    def test_invalid_score_controls_are_rejected(self):
        self._load()
        for params in (
            {"min_score_variants": 0},
            {"min_score_overlap": 1.01},
            {"min_score_overlap": float("nan")},
            {"moderate_score_overlap": 0.9, "high_score_overlap": 0.8},
            {"min_compared_variants": 2},
        ):
            with self.assertRaises(OperationError) as error:
                self._audit(**params)
            self.assertEqual(error.exception.code, "invalid_params")

    def test_score_and_audit_share_the_approved_dashboard_target(self):
        from genomi.runtime import context

        self._load({100, 200})
        target = context.active_agi_record()["agi_id"]
        audit = self._audit(min_score_variants=1, agi_id=target, term_status="matched")
        score = call_operation(
            "prs.calculate_score", {"min_score_variants": 1, "pgs_id": "PGS900001", "agi_id": target}
        )
        self.assertEqual(audit["sample_qc"], score["sample_qc"])
        self.assertEqual(audit["score_terms"]["total"], 2)
        self.assertEqual(score["score_result"]["raw_weighted_score"], 2)

    def test_zero_dosage_is_covered_and_unresolved_contributions_are_signed(self):
        self._load({100, 400})
        audit = self._audit(min_score_variants=1)
        score = call_operation("prs.calculate_score", {"min_score_variants": 1, "pgs_id": "PGS900001"})
        for result in (audit, score):
            qc = result["sample_qc"]
            self.assertEqual(qc["overlap_fraction"], 0.5)
            self.assertEqual(
                qc["absolute_weight_coverage"],
                {
                    "status": "completed",
                    "matched": 2.5,
                    "total": 3.75,
                    "fraction": 2 / 3,
                },
            )
        self.assertEqual(score["score_result"]["raw_weighted_score"], 1.0)
        self.assertEqual(
            score["score_result"]["unresolved_contribution_bounds"],
            {
                "status": "completed",
                "method": "independent_diploid_additive_terms",
                "minimum": -0.5,
                "maximum": 2.0,
            },
        )
        terms = present_result("prs.check_score_overlap", audit)["score_terms"]["rows"]
        self.assertEqual(
            [r["status"] for r in terms], ["matched", "missing", "missing", "matched"]
        )
        self.assertEqual(terms[-1]["effect_allele_dosage"], 0)
        self.assertEqual(terms[-1]["contribution"], 0)
        self.assertEqual(terms[0]["match_type"], "direct_allele_count")
        self.assertEqual(terms[-1]["match_type"], "reference_homozygous_inferred")
        self.assertEqual(terms[1]["reason"], "no_record_at_locus")

    def test_unresolved_terms_rank_by_magnitude_before_score_is_ready(self):
        self._load({100})
        result = self._audit(
            term_status="unresolved", order_by="absolute_weight", limit=2
        )
        self.assertEqual(result["status"], "insufficient_overlap")
        envelope = result["evidence_envelope"]
        self.assertEqual(envelope["finding_state"], "evidence_present")
        self.assertEqual(envelope["answer_readiness"], "scoped_answer_only")
        self.assertEqual(envelope["observations"]["selected_term_count"], 3)
        self.assertEqual(envelope["observations"]["returned_term_count"], 2)
        self.assertEqual(envelope["query_scope"]["term_status"], "unresolved")
        page = result["score_terms"]
        self.assertEqual(page["total"], 3)
        self.assertEqual([r["pos"] for r in page["rows"]], [400, 200])
        next_page = self._audit(
            term_status="unresolved",
            order_by="absolute_weight",
            limit=2,
            offset=page["next_offset"],
        )
        self.assertEqual(
            [r["effect_weight"] for r in next_page["score_terms"]["rows"]], [-0.25]
        )
        self.assertEqual(result["sample_qc"], next_page["sample_qc"])

    def test_repeated_terms_have_stable_order_and_independent_rows(self):
        self._load(rows=["1\t100\tC\tA\t-1", "1\t100\tC\tA\t1", "1\t400\tT\tC\t20"])
        params = dict(term_status="matched", order_by="absolute_contribution")
        first = self._audit(limit=1, **params)["score_terms"]
        rest = self._audit(limit=2, offset=first["next_offset"], **params)[
            "score_terms"
        ]
        rows = first["rows"] + rest["rows"]
        self.assertEqual([r["source_row_number"] for r in rows], [2, 3, 4])
        self.assertEqual([r["contribution"] for r in rows], [-2, 2, 0])
        self.assertEqual(
            self._audit(term_status="missing")["score_terms"]["coverage_state"],
            "in_scope_empty",
        )

    def test_zero_weights_have_no_defined_coverage_ratio(self):
        self._load(rows=["1\t100\tC\tA\t0"])
        self.assertEqual(
            self._audit()["sample_qc"]["absolute_weight_coverage"]["status"],
            "zero_total_absolute_weight",
        )

    def test_missing_high_weight_non_autosomal_term_limits_interpretation(self):
        self._load(
            rows=[
                "1\t100\tC\tA\t1",
                "X\t500\tG\tA\t-97",
                "1\t300\tG\tA\t1",
                "1\t200\tG\tT\t1",
            ]
        )
        audit = self._audit(order_by="absolute_weight", limit=1)
        self.assertEqual(audit["sample_qc"]["overlap_fraction"], 0.75)
        self.assertEqual(
            audit["sample_qc"]["absolute_weight_coverage"]["fraction"], 0.03
        )
        largest = audit["score_terms"]["rows"][0]
        self.assertEqual((largest["chrom"], largest["status"]), ("X", "missing"))
        result = call_operation("prs.calculate_score", {"min_score_variants": 1, "pgs_id": "PGS900001"})
        self.assertEqual(
            result["score_result"]["unresolved_contribution_bounds"]["status"],
            "outside_diploid_autosomal_scope",
        )

    def test_invalid_audit_selection_is_rejected_before_read(self):
        for params in (
            {"offset": -1},
            {"limit": 26},
            {"limit": False},
            {"term_status": "unknown"},
            {"term_status": "missing", "order_by": "absolute_contribution"},
        ):
            with (
                self.subTest(params=params),
                self.assertRaises(OperationError) as raised,
            ):
                self._audit(**params)
            self.assertEqual(raised.exception.code, "invalid_params")

    def test_bounded_mcp_pages_preserve_file_order(self):
        self._load(rows=["1\t100\tC\tA\t0.5"] * 30)
        result = call_operation(
            "genomi.invoke",
            {
                "tool": "prs.check_score_overlap",
                "params": {"pgs_id": "PGS900001", "limit": 25},
            },
        )
        page = present_result("genomi.invoke", result)["score_terms"]
        self.assertEqual(len(page["rows"]), 25)
        self.assertEqual(page["next_offset"], 25)
        end = self._audit(offset=30)["score_terms"]
        self.assertEqual(
            (end["total"], end["coverage_state"], end["rows"]),
            (30, "in_scope_empty", []),
        )
        rest = self._audit(offset=page["next_offset"])
        self.assertEqual(
            [r["source_row_number"] for r in rest["score_terms"]["rows"]],
            list(range(27, 32)),
        )
        defaults = {p["parameter"]: p["value"] for p in rest["defaults_applied"]}
        self.assertEqual(defaults["term_status"], "all")
        self.assertEqual(defaults["order_by"], "score_file")
        self.assertEqual(defaults["limit"], 10)

    def test_corrupt_score_indices_require_a_fresh_import(self):
        from genomi.capabilities.prs import scoring_files
        from genomi.runtime.sqlite_support import connect_sqlite

        path = self._write_scoring_file()
        imported = call_operation(
            "prs.import_scoring_file", {"scoring_file": str(path)}
        )
        directory = imported["score_cache"]["score_dir"]
        with connect_sqlite(scoring_files.variants_db_path(directory)) as db:
            db.execute(
                "update score_variants set variant_index = 500 where variant_index = 0"
            )
            db.commit()
        self.assertEqual(
            scoring_files.validate_score_cache(directory)["reason"],
            "invalid_variants_db",
        )
