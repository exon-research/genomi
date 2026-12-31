from __future__ import annotations

import unittest

from genomi.active_genome_index import dosage as agi_dosage

from tests.support.capabilities.prs_contract import (
    insert_array_prs_record,
    insert_prs_record,
    memory_prs_index,
    score_variant,
)


class PrsDosageContractTests(unittest.TestCase):
    def test_literal_calls_require_both_score_alleles_even_at_zero_copies(self):
        for alt in ("T", "T,<NON_REF>"):
            for genotype, copies in (("0/0", 2), ("0/1", 1), ("1/1", 0), ("0", 1)):
                with self.subTest(alt=alt, genotype=genotype):
                    connection = memory_prs_index()
                    self.addCleanup(connection.close)
                    insert_prs_record(connection, pos=100, ref="C", alt=alt, genotype=genotype)
                    terms = [
                        score_variant(pos=100, effect_allele=effect, other_allele=other)
                        for effect, other in ("GC", "CG", "CT")
                    ]
                    wrong_effect, wrong_other, control = agi_dosage.dosage_for_variants(connection, terms)
                    self.assertEqual((wrong_effect["status"], wrong_other["status"]), ("missing", "missing"))
                    self.assertEqual(control["effect_allele_dosage"], copies)

    def test_equal_calls_at_distinct_sites_have_independent_evidence(self):
        connection = memory_prs_index()
        self.addCleanup(connection.close)
        for pos in (100, 200):
            insert_prs_record(connection, pos=pos, ref="A", alt="G", genotype="0/1")
        terms = [score_variant(pos=pos, effect_allele="G", other_allele="A") for pos in (200, 100)]
        first, second = agi_dosage.dosage_for_variants(connection, terms)
        self.assertEqual([first["record"]["pos"], second["record"]["pos"]], [200, 100])
        first["record"]["observed_alleles"].clear()
        self.assertEqual(second["record"]["observed_alleles"], ["A", "G"])

    def test_sparse_panel_seeks_only_requested_point_calls(self):
        connection = memory_prs_index()
        self.addCleanup(connection.close)
        connection.executescript("""
            create index records_region_idx on records(chrom, pos, end);
            create index records_offset_sample_idx on records(offset, sample_index);
            with recursive ids(p) as (values(1) union all select p+1 from ids where p<100000)
            insert into records(chrom,chrom_sort,pos,end,ref,alt,filter,format,genotype,
                                record_kind,observed_alleles,offset,sample_index)
            select '1',1,p,p,'A','G','PASS','GT','0/1','variant_call','["A","G"]',p,0 from ids;
        """)
        # Count SQLite virtual machine instructions instead of wall-clock time.
        ticks = []
        connection.set_progress_handler(lambda: ticks.append(1), 100)
        panel = [score_variant(pos=i * 101, effect_allele="G", other_allele="A") for i in range(1, 101)]
        rows = agi_dosage.dosage_for_variants(connection, panel)
        self.assertEqual([r["contribution"] for r in rows], [1.0] * 100)
        self.assertLess(len(ticks) * 100, 100_000)

    def test_equal_counts_cannot_hide_discordant_ref_or_called_alleles(self):
        for ref, alt, genotype, expected in (
            ("A", "G,C", "2|0", "matched"),
            ("A", "C,G", "0/2", "excluded"),
            ("C", "A", "0/1", "excluded"),
        ):
            with self.subTest(ref=ref, alt=alt, genotype=genotype):
                connection = memory_prs_index()
                self.addCleanup(connection.close)
                insert_prs_record(connection, pos=100, ref="A", alt="C,G", genotype="0/1")
                connection.execute("update records set offset=99")
                insert_prs_record(connection, pos=100, ref=ref, alt=alt, genotype=genotype)
                term = score_variant(pos=100, effect_allele="A", other_allele="")
                result = agi_dosage.dosage_for_variant(connection, term)
                self.assertEqual(result["status"], expected)
                if expected == "excluded":
                    self.assertEqual(result["reason"], "conflicting_genotype_calls")
                else:
                    self.assertEqual(result["effect_allele_dosage"], 1)

    def test_dosage_requires_concordant_counts_and_ploidy(self) -> None:
        for first, second in (("0/0", "1/1"), ("1/1", "0/0"), ("0/1", "1"), ("0/1", "1|0")):
            with self.subTest(first=first, second=second):
                connection = memory_prs_index()
                self.addCleanup(connection.close)
                insert_prs_record(connection, pos=100, ref="A", alt="G", genotype=first)
                connection.execute("update records set offset=99")
                insert_prs_record(connection, pos=100, ref="A", alt="G", genotype=second)
                variant = score_variant(pos=100, effect_allele="G", other_allele="A")
                result = agi_dosage.dosage_for_variant(connection, variant)
                if second == "1|0":
                    self.assertEqual(result["contribution"], 1.0)
                    self.assertEqual(result["record"]["genotype"], first)
                    self.assertEqual(result["record"]["record_offset"], 99)
                else:
                    self.assertEqual((result["status"], result["reason"]),
                                     ("excluded", "conflicting_genotype_calls"))
                    self.assertIsNone(result.get("record"))

    def test_harmonization_does_not_count_third_allele_as_reference_homozygous(self) -> None:
        connection = memory_prs_index()
        insert_prs_record(connection, pos=100, ref="A", alt="G", genotype="0/1")
        variant = score_variant(pos=100, effect_allele="C", other_allele="A")

        result = agi_dosage.dosage_for_variant(connection, variant)

        self.assertEqual(result["status"], "missing")
        self.assertEqual(result["reason"], "genotype_allele_outside_score_alleles")

    def test_harmonization_allows_reference_block_zero_dosage(self) -> None:
        connection = memory_prs_index()
        insert_prs_record(connection, pos=100, ref="A", alt=".", genotype="0/0")
        variant = score_variant(pos=100, effect_allele="C", other_allele="A")

        result = agi_dosage.dosage_for_variant(connection, variant)

        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["effect_allele_dosage"], 0.0)
        self.assertEqual(result["match_type"], "reference_homozygous_inferred")

    def test_harmonization_counts_exact_gvcf_reference_block_effect_dosage(self) -> None:
        connection = memory_prs_index()
        insert_prs_record(connection, pos=100, ref="A", alt="<NON_REF>", genotype="0/0")
        variant = score_variant(pos=100, effect_allele="A", other_allele="G")

        result = agi_dosage.dosage_for_variant(connection, variant)

        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["effect_allele_dosage"], 2.0)
        self.assertEqual(result["match_type"], "reference_homozygous_inferred")

    def test_span_evidence_retains_the_original_anchor_and_end(self) -> None:
        connection = memory_prs_index()
        self.addCleanup(connection.close)
        insert_prs_record(connection, pos=100, ref="A", alt="<NON_REF>", genotype="0/0")
        connection.execute("update records set end=180, depth=8")
        variant = score_variant(pos=155, effect_allele="T", other_allele="C")
        result = agi_dosage.dosage_for_variant(connection, variant)
        self.assertEqual((result["pos"], result["reason"]), (155, "unresolved_reference_base"))
        anchor = result["record"]
        self.assertEqual((anchor["pos"], anchor["end"], anchor["ref"], anchor["depth"]), (100, 180, "A", 8))

    def test_array_harmonization_counts_effect_without_other_allele(self) -> None:
        connection = memory_prs_index()
        insert_array_prs_record(connection, pos=100, genotype="AG")
        variant = score_variant(pos=100, effect_allele="G", other_allele="")

        result = agi_dosage.dosage_for_variant(connection, variant)

        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["effect_allele_dosage"], 1.0)
        self.assertEqual(result["match_type"], "consumer_array_letter_count")
        self.assertEqual(result["record"]["genotype"], "AG")

    def test_array_harmonization_counts_zero_without_other_allele(self) -> None:
        connection = memory_prs_index()
        insert_array_prs_record(connection, pos=100, genotype="AA")
        variant = score_variant(pos=100, effect_allele="G", other_allele="")

        result = agi_dosage.dosage_for_variant(connection, variant)

        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["effect_allele_dosage"], 0.0)
        self.assertEqual(result["match_type"], "consumer_array_letter_count")

    def test_array_harmonization_rejects_third_allele_with_complete_score_model(self) -> None:
        connection = memory_prs_index()
        insert_array_prs_record(connection, pos=100, genotype="AG")
        variant = score_variant(pos=100, effect_allele="G", other_allele="T")

        result = agi_dosage.dosage_for_variant(connection, variant)

        self.assertEqual(result["status"], "missing")
        self.assertEqual(result["reason"], "genotype_allele_outside_score_alleles")

    def test_array_harmonization_treats_no_call_as_missing_not_filter_exclusion(self) -> None:
        connection = memory_prs_index()
        insert_array_prs_record(connection, pos=100, genotype="--", filter_value="NO_CALL")
        variant = score_variant(pos=100, effect_allele="G", other_allele="A")

        result = agi_dosage.dosage_for_variant(connection, variant)

        self.assertEqual(result["status"], "missing")
        self.assertEqual(result["reason"], "no_call")


if __name__ == "__main__":
    unittest.main()
