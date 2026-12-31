"""Compare indexed closed-interval access with a direct overlap oracle."""

from random import Random

import pytest

from tests.test_reference_confidence import build


@pytest.mark.parametrize("deferred", [False, True])
def test_region_and_panel_boundaries(tmp_path, deferred):
    random = Random(217)
    intervals = [(1, 600_000_000), (600_000_010, 600_000_010)]
    for edge in (1024, 16384, 262144, 4194304, 67108864, 536870912):
        for delta in (-1, 0, 1):
            start = edge + delta
            for end in (start, start + 1, start + 100):
                intervals.append((start, end))
    for _ in range(200):
        start = random.randrange(1, 2_000_000)
        intervals.append((start, start + random.randrange(1, 200_000)))
    intervals.sort()
    # Exercise the root bin with synthetic contigs that admit 600 Mb spans.
    rows = [
        f"chrUn_a {lo} rs{i} A <DEL> . PASS END={hi} GT:DP:GQ 0/1:24:70"
        for i, (lo, hi) in enumerate(intervals)
    ]
    rows.append("chrUn_b 1 . A <NON_REF> . PASS END=600000000 GT:DP:GQ 0/0:24:70")
    reader = build(tmp_path, *rows, deferred=deferred)
    positions = [1, 600_000_000, 600_000_001, 600_000_010]
    for start, end in intervals[::7]:
        positions.extend([start, end, end + 1])
    windows = [
        (random.choice(["Un_a", "chrUn_a"]), p, p + length)
        for p in positions
        for length in (0, 117)
    ]
    results = reader.query_regions(windows, limit=1000)
    assert len(results) == len(windows)
    for (_, start, end), group in zip(windows, results, strict=True):
        expected = sorted(
            f"rs{i}" for i, (a, b) in enumerate(intervals) if a <= end and b >= start
        )
        assert sorted(row["rsid"] for row in group) == expected
    probes = [("chrUn_b", 1), ("Un_b", 600_000_000), ("Un_b", 600_000_001), ("Un_a", 600_000_000)]
    assert [r["state"] for r in reader.classify_site_calls(probes)] == [
        "called",
        "called",
        "no_record",
        "overlapping_variant",
    ]
    dosage = reader.dosage_for_variants(
        [
            dict(
                chrom=c,
                pos=p,
                reference_allele="A",
                effect_allele="A",
                other_allele="G",
                effect_weight=1,
                variant_index=i,
            )
            for i, (c, p) in enumerate(probes)
        ]
    )
    assert [r["status"] for r in dosage] == ["matched", "matched", "missing", "missing"]
    assert dosage[-1]["reason"] == "overlapping_variant"


def test_partial_coverage_withholds_totals_until_blockers_are_known(tmp_path):
    reader = build(
        tmp_path,
        "1 1 . A <NON_REF> . PASS END=90 GT:DP:GQ 0/0:30:90",
        "1 40 . A <DEL> . PASS END=50 GT:DP:GQ 1/1:30:90",
    )
    partial = reader.coverage("1", 1, 90, limit=1)
    assert partial["truncated"] and len(partial["records"]) == 1
    assert partial["covered_fraction"] is None and partial["covered_bases"] is None
    assert partial["segments"] == []
    complete = reader.coverage("1", 1, 90, limit=2)
    assert not complete["truncated"] and complete["covered_bases"] == 79


def test_conflicts_and_missing_quality_do_not_support_negative_screen(tmp_path):
    reader = build(
        tmp_path,
        "1 100 . A <DEL> . PASS END=110 GT:DP:GQ 0/1:25:60",
        "1 105 . T C . PASS . GT:DP:GQ 0/1:31:90",
        "1 120 . T C . PASS . GT:DP:GQ 0/0:31:90",
        "1 120 . T C . PASS . GT:DP:GQ 1/1:31:90",
        "1 125 . T C . PASS . GT:DP:GQ 0/1:31:90",
        "1 125 . T C . PASS . GT:DP:GQ 1/0:31:90",
        "1 130 . A G . PASS . GT 1/1",
        "1 135 . A G . PASS . GT:DP:GQ 1/1:0:1",
    )
    probes = [("1", p) for p in (105, 120, 125, 130, 135)]
    assert [r["state"] for r in reader.classify_site_calls(probes)] == [
        "conflicting_calls",
        "conflicting_calls",
        "called",
        "low_quality_call",
        "low_quality_call",
    ]
    doses = reader.dosage_for_variants(
        [
            dict(
                chrom=c,
                pos=p,
                effect_allele="G",
                other_allele="A",
                effect_weight=1,
                variant_index=i,
            )
            for i, (c, p) in enumerate(probes[-2:])
        ]
    )
    assert doses[0]["effect_allele_dosage"] == 2
    assert (
        doses[1]["status"] == "missing"
        and doses[1]["reason"] == "zero_depth_variant_call"
    )


def test_dense_and_sparse_panels_agree_with_duplicates_and_aliases(tmp_path):
    reader = build(
        tmp_path,
        "1 10 . A <NON_REF> . PASS END=1500 GT:DP:GQ 0/0:22:90",
        "1 512 . A <DEL> . PASS END=530 GT:DP:GQ 0/1:30:90",
    )
    sites = [("chr1" if i % 2 else "1", i) for i in range(1, 1601)]
    sites += sites[500:540]
    terms = [
        dict(
            chrom=c,
            pos=p,
            reference_allele="A",
            effect_allele="A",
            other_allele="G",
            variant_index=i,
            effect_weight=1,
        )
        for i, (c, p) in enumerate(sites)
    ]
    for fn, values in (
        (reader.classify_site_calls, sites),
        (reader.dosage_for_variants, terms),
    ):
        dense = fn(values)
        sparse = [
            r for i in range(0, len(values), 100) for r in fn(values[i : i + 100])
        ]
        assert dense == sparse


def test_variant_pages_keep_spanning_calls_once_and_skip_gaps(tmp_path):
    reader = build(
        tmp_path,
        "chr1 5 rs5 A <DEL> . PASS END=80 GT:DP 0/1:20",
        "chr1 10 rs10 A G . PASS . GT:DP:FT 0/1:3:LowDP",
        "chr1 10 rs10 A G . PASS . GT:DP:FT 0/1:31:PASS",
        "chr1 10 rs10 A G . PASS . GT:DP:FT 0/1:32:PASS",
        "chr1 22 rs22 A G . PASS . GT:DP 0/1:22",
        "chr1 30 rs30 A G . PASS . GT:DP 0/1:30",
        "chr1 45 rs45 A G . PASS . GT:DP 0/1:45",
        "chr1 70 rs70 A G . PASS . GT:DP 0/1:70",
        "chr2 12 rs12 A G . PASS . GT:DP 0/1:12",
    )
    intervals = [
        ("1", 60, 70), ("chr1", 18, 30), ("2", 12, 12),
        ("1", 10, 20), ("chr1", 11, 12), ("chr1", 60, 70),
    ]
    pages = [reader.query_interval_variants(intervals, skip=skip, limit=2) for skip in (0, 2, 4, 6)]
    assert [[(r["id"], r["depth"]) for r in page] for page in pages] == [
        [("rs5", 20), ("rs10", 31)], [("rs22", 22), ("rs30", 30)],
        [("rs70", 70), ("rs12", 12)], [],
    ]


def test_anchor_and_region_limits_preserve_target_order_and_spans(tmp_path):
    reader = build(
        tmp_path,
        "chr1 3 rs3 A <DEL> . PASS END=20 GT 0/1",
        "chr1 8 rs8 A <DEL> . PASS END=23 GT 0/1",
        "chr1 10 rs10;rs11 A G . PASS . GT 0/1",
        "chr1 10 rs10 A C . PASS . GT 1/1",
    )
    sites = [("1", 10), "rs11", ("chr1", 22), "rs8", "RS10"]
    assert [[row["alt"] for row in group] for group in reader.query_anchors(sites, limit=1)] == [
        ["G"], ["G"], [], ["<DEL>"], ["G"],
    ]
    windows = [("1", 10, 10), ("chr1", 10, 11), ("1", 22, 22), ("1", 10, 10)]
    assert [[row["pos"] for row in group] for group in reader.query_regions(windows, limit=2)] == [
        [10, 10], [3, 8], [8], [10, 10],
    ]
