"""Panel calls must support the same dosage model as personal calls."""

import unittest

from genomi.runtime.libraries import reference_genotypes as panel


def site(gt, *, fmt="GT", site_filter="PASS", ref="A", alt="C", chrom="chr1"):
    return f"{chrom}\t100\t.\t{ref}\t{alt}\t.\t{site_filter}\t.\t{fmt}\t{gt}".encode()


def match(*lines, effect="C", other="A", samples=1):
    request = panel.VariantRequest(0, "1", 100, effect, other)
    row, = panel._match_window([request], list(lines), samples)
    return row[1], row[4]


class PanelCallTests(unittest.TestCase):
    def test_quality_failure_in_one_sample_withholds_the_term(self):
        for row in (
            site("0/1\t1/1", site_filter="LowQual"),
            site("0/1:PASS\t1/1:LowQual", fmt="GT:FT"),
            site("0/1:0\t1/1:15", fmt="GT:DP"),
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
