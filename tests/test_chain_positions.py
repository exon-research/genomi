"""Check indexed coordinate decisions against explicit per-base observations."""

import gzip
import random
from collections import defaultdict

import pytest

from genomi.runtime.liftover import (
    LiftOver,
    LiftoverConfigurationError,
    chain_file_path,
)


def local_map(root, text):
    path = chain_file_path("37", "38", root=root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(text.encode("ascii")))
    return LiftOver("37", "38", root=root)


def test_spans_through_ends_nested_hits_and_exact_ties(tmp_path):
    text = """# Nested placements in unsorted input
chain 10 chr1 100 + 4 6 chrX 100 + 50 52 1
2

chain 90 chr1 100 + 0 80 chr1 100 - 0 80 2
80

chain 5 chr1 100 + 0 3 chr1 100 - 0 3 3
3

chain 10 chr1 100 + 5 7 chr1 100 - 5 7 4
2

chain 2 chr1 100 + 20 80 chr1 100 - 20 80 5
60

chain 2 chr1 100 + 80 82 chr1 100 - 80 82 6
2
"""
    remap = local_map(tmp_path, text)
    for pos in range(1, 101):
        unique = pos == 4 or 8 <= pos <= 20 or 81 <= pos <= 82
        expected = ("1", 101 - pos, "-") if unique else None
        assert remap.lift_position_full("1", pos) == expected
    assert remap.lift_span("1", 4, 5) is None
    assert remap.lift_span("1", 8, 13) == ("1", 81, "-")
    assert remap.lift_span("1", 20, 2) is None
    assert remap.lift_span("1", 81, 2) == ("1", 19, "-")


def test_multiple_contigs_overlaps_and_gaps_by_direct_enumeration(tmp_path):
    rng = random.Random(9281)
    expected = defaultdict(list)
    records = []
    for i in range(450):
        src = rng.choice(["chr1", "chr3", "chrM"])
        dst = rng.choice(["chr1", "chrX"])
        strand = rng.choice(["+", "-"])
        a, b, sg, tg = [rng.randrange(1, 19) for _ in range(4)]
        start, target = rng.randrange(4_000), rng.randrange(4_000)
        records.append(
            f"chain {i + 1} {src} 4100 + {start} {start + a + sg + b} "
            f"{dst} 4100 {strand} {target} {target + a + tg + b} {i + 1}\n"
            f"{a} {sg} {tg}\n{b}\n\n"
        )
        for s, t, width in [(start, target, a), (start + a + sg, target + a + tg, b)]:
            for j in range(width):
                p = t + j
                expected[src, s + j + 1].append(
                    (dst, p + 1 if strand == "+" else 4100 - p, strand)
                )
    remap = local_map(tmp_path, "".join(records))
    categories = set()
    for src in ("chr1", "chr3", "chrM"):
        for pos in range(1, 4101):
            hits = expected[src, pos]
            categories.add(min(len(hits), 3))
            assert remap.lift_position_full(src, pos) == (
                hits[0] if len(hits) == 1 else None
            )
    assert categories == {0, 1, 2, 3}


@pytest.mark.parametrize(
    "extra",
    [
        "chain 4 chr1 20 + 0 4 chr1 20 + 0 4 2\n3\n",
        "chain 4 chr1 20 + 0 4 chr1 20 + 0 4 2\n3 -1 -1\n2\n",
        "chain 4 chr1 20 + 0 4 chr1 20 + 0 4 2\n0 2 2\n2\n",
        "chain 4 chr1 20 + 0 4 chr1 20 + 0 3 2\n2 0 -1\n2\n",
        "chain 4 chr1 20 + 0 4 chr1 20 + 17 21 2\n4\n",
        "chain 4 chr1 21 + 0 4 chr1 20 + 0 4 2\n4\n",
        "broken chain line\n",
    ],
)
def test_malformed_competitor_invalidates_whole_mapping(tmp_path, extra):
    valid = "chain 1 chr1 20 + 0 4 chr1 20 + 0 4 1\n4\n\n"
    with pytest.raises(LiftoverConfigurationError):
        local_map(tmp_path, valid + extra)
