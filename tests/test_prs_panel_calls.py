"""Panel calls must support the same dosage model as personal calls."""

import unittest

from genomi.active_genome_index.coordinate_build import ContigBounds
from genomi.runtime.libraries import reference_genotypes as panel


def site(gt, *, fmt="GT", site_filter="PASS", ref="A", alt="C", chrom="chr1"):
    return f"{chrom}\t100\t.\t{ref}\t{alt}\t.\t{site_filter}\t.\t{fmt}\t{gt}".encode()


def match(*lines, effect="C", other="A", samples=1):
    request = panel.VariantRequest(0, "1", 100, effect, other)
    row, = panel._match_window([request], list(lines), samples, bounds=ContigBounds([], panel.PANEL_GENOME_BUILD))
    return row[1], row[4]


class PanelCallTests(unittest.TestCase):
    def test_every_diploid_pair_counts_copies_in_original_alt_order(self):
        for alt_count in (1, 2, 3, 9, 10):
            with self.subTest(alt_count=alt_count):
                pairs = [(i, j) for i in range(alt_count + 1) for j in range(alt_count + 1)]
                calls = "\t".join(f"{i}{'|' if i % 2 else '/'}{j}" for i, j in pairs).encode()
                counts = panel._alt_dosages(calls, len(pairs), alt_count)
                self.assertEqual(counts.tolist(), [
                    [pair.count(alt) for pair in pairs] for alt in range(1, alt_count + 1)
                ])

    def test_fixed_width_calls_require_valid_digits_and_delimiters(self):
        for gt in ("0|3", "0|:", "/|2", "0!2", "1|2 0|0"):
            with self.subTest(gt=gt):
                self.assertEqual(match(site(gt, alt="C,G"), other=None), (panel.STATE_NOT_IN_PANEL, None))
        self.assertEqual(match(site("1|2 0|0", alt="C,G"), samples=2, other=None),
                         (panel.STATE_NOT_IN_PANEL, None))

    def test_unresolved_alleles_cannot_be_counted_as_non_effect_copies(self):
        for alt in ("C,N", "C,*", "C,<DEL>"):
            self.assertEqual(match(site("1/2", alt=alt), other=None), (panel.STATE_NOT_IN_PANEL, None))
            self.assertEqual(match(site("1/0", alt=alt), other=None), (panel.STATE_FOUND, bytes([1])))

    def test_unresolved_split_copies_match_the_joint_call(self):
        pair = dict(effect="A", other="C", samples=2)
        literal = site("1|0\t0|0")
        for alt in ("*", "N", "AN", "<NON_REF>", "<*>"):
            with self.subTest(alt=alt):
                joint = site("1|2\t0|0", alt=f"C,{alt}")
                self.assertEqual(match(joint, **pair), (panel.STATE_NOT_IN_PANEL, None))
                for calls in ("0|1\t0|0", "0|0\t./."):
                    sibling = site(calls, alt=alt)
                    for rows in ((literal, sibling), (sibling, literal)):
                        self.assertEqual(match(*rows, **pair), match(joint, **pair))
                uncalled = site("0|0\t0|0", alt=alt)
                self.assertEqual(match(literal, uncalled, **pair), (panel.STATE_FOUND, bytes([1, 2])))

    def test_quality_failure_in_one_sample_withholds_the_term(self):
        for row in (
            site("0/1\t1/1", site_filter="LowQual"),
            site("0/1:PASS\t1/1:LowQual", fmt="GT:FT"),
            site("0/1:0\t1/1:15", fmt="GT:DP"),
            site("0/0:0:.\t1/1:15:.", fmt="GT:DP:MIN_DP"),
            site("0/1:8\t0/0:0", fmt="GT:GQ"),
            site("0/1:8,7\t0/1:0,0", fmt="GT:AD"),
            site("0/1:0/0\t1/1:0/1", fmt="GT:GT"),
            site("0/1\t1/1:1/1"),
        ):
            with self.subTest(row=row):
                self.assertEqual(match(row, samples=2), (panel.STATE_NOT_IN_PANEL, None))
        passing = site("0/1:12:PASS\t1/1:12:.", fmt="GT:DP:FT", site_filter=".")
        self.assertEqual(match(passing, samples=2), (panel.STATE_FOUND, bytes([1, 2])))

    def test_failed_split_call_cannot_supply_implicit_reference_copies(self):
        rows = [site("0/1"), site("0/0:LowQual", alt="G", fmt="GT:FT")]
        for order in (rows, rows[::-1]):
            self.assertEqual(match(*order, effect="A", other="C"), (panel.STATE_NOT_IN_PANEL, None))

    def test_only_the_requested_locus_can_establish_a_panel_genotype(self):
        unrelated = site("1/1", chrom="chr2")
        self.assertEqual(match(unrelated), (panel.STATE_NOT_IN_PANEL, None))
        self.assertEqual(match(unrelated, site("0/1", chrom="1")), (panel.STATE_FOUND, bytes([1])))
        for ref in ("T", "AC"):
            self.assertEqual(match(site("0/1"), site("1/1", ref=ref, alt="G")), (panel.STATE_NOT_IN_PANEL, None))

    def test_two_alternate_score_alleles_require_two_eligible_copies(self):
        pair = dict(effect="C", other="G", samples=3)
        joint = site("1/1\t1/2\t2/2", alt="C,G")
        split = [site("1/1\t0/1\t0/0"), site("0/0\t1/0\t1/1", alt="G")]
        for rows in ([joint], split, split[::-1]):
            self.assertEqual(match(*rows, **pair), (panel.STATE_FOUND, bytes([2, 1, 0])))
        ref_carrier = site("1/1\t0/2\t2/2", alt="C,G")
        self.assertEqual(match(ref_carrier, **pair), (panel.STATE_NOT_IN_PANEL, None))

    def test_phased_split_rows_need_a_consistent_copy_assignment(self):
        pair = dict(effect="C", other="G")
        first = site("1|0:7", fmt="GT:PS")
        for gt, expected in (("1|0:7", None), ("0|1:7", bytes([1])), ("1|0:8", bytes([1]))):
            second = site(gt, fmt="GT:PS", alt="G")
            self.assertEqual(match(first, second, **pair)[1], expected)
        self.assertEqual(match(site("0|1"), site("1|0")), (panel.STATE_NOT_IN_PANEL, None))
        self.assertEqual(match(site("|0|1")), (panel.STATE_FOUND, bytes([1])))
