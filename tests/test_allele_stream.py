"""Single-pass comparisons preserve coordinates, original records and dosage uncertainty."""

from pathlib import Path

import pytest

from genomi import Callsets
from tests.test_callsets import indexed


@pytest.fixture
def data(tmp_path):
    paths = {
        "a": indexed(
            tmp_path,
            "first",
            [
                "chr1 50 . G <NON_REF> . PASS END=75 GT 0/0",
                "chr1 98 . TAG TAA . PASS . GT 0/0",
                "chr1 99 . A C,G 40 PASS . GT:DP 0|2:9",
                "chr1 99 x A G 5 q10 . GT:DP 0/0:1",
                "chr1 104 . C T . PASS . GT 1/.",
                "chr1 120 . A *,C,<DEL>,G . PASS END=145 GT 1/4",
                "chrMT 60 . A C . PASS . GT 1",
            ],
        ),
        "b": indexed(
            tmp_path,
            "second",
            [
                "1 51 . A C . PASS . GT 0/1",
                "1 99 . A G,C 12 PASS . GT:DP 1/2:5",
                "1 100 . G A . PASS . GT 0/1",
                "1 101 . A T . PASS . GT 1/1",
                "1 120 . A G . PASS . GT 1/1",
            ],
            csi=True,
        ),
    }
    bed = tmp_path / "a.bed"
    bed.write_text("1\t49\t51\n1\t98\t101\n")
    return Callsets(paths, genome_build="GRCh38", beds={"a": bed})


def keys(entries):
    return [(g["chrom"], g["pos"], g["ref"], g["alt"]) for g in entries]


def copies(group, label):
    return [r["copies"] for r in group["samples"][label]["records"]]


def test_union_keys_zero_copies_no_call_and_coverage(data):
    with data as panel:
        rows = list(panel.iter_alleles())
        assert keys(rows) == [
            ("1", 51, "A", "C"),
            ("1", 98, "TAG", "TAA"),
            ("1", 99, "A", "C"),
            ("1", 99, "A", "G"),
            ("1", 100, "G", "A"),
            ("1", 101, "A", "T"),
            ("1", 104, "C", "T"),
            ("1", 120, "A", "C"),
            ("1", 120, "A", "G"),
            ("MT", 60, "A", "C"),
        ]
        # A reference run is not an observation of a specific ALT.
        assert copies(rows[0], "a") == []
        assert panel.query("chr1", 51)["a"]["records"][0]["genotype"] == "0/0"
        assert rows[0]["samples"]["a"]["mask_overlap"] == "full"
        assert rows[1]["samples"]["a"]["mask_overlap"] == "partial"
        assert copies(rows[2], "a") == [0]
        assert copies(rows[3], "a") == [1, 0]
        assert copies(rows[3], "b") == [1]
        assert rows[3]["samples"]["a"]["records"][1]["filter"] == "q10"
        assert copies(rows[6], "a") == [None]
        assert copies(rows[7], "a") == [0]
        assert copies(rows[8], "a") == [1]
        assert rows[8]["samples"]["a"]["records"][0]["alt_index"] == 4
        assert copies(rows[-1], "a") == [1]
        assert rows[-1]["samples"]["b"]["reason"] == "contig_not_indexed"
        assert list(panel.iter_alleles("absent")) == []
        assert list(panel.join_sites(iter([]))) == []


def test_scope_is_emitted_anchor_while_masks_follow_both_spans(data):
    with data as panel:
        rows = list(panel.iter_alleles("chr1", 99, 100, trim=True))
        assert keys(rows) == [
            ("1", 99, "A", "C"),
            ("1", 99, "A", "G"),
            ("1", 100, "G", "A"),
        ]
        assert copies(rows[-1], "a") == [0]
        assert copies(rows[-1], "b") == [1]
        match = rows[-1]["samples"]["a"]
        assert match["mask_overlap"] == "full"
        assert match["records"][0]["mask_overlap"] == "partial"
        assert match["records"][0]["basis"] == "trimmed"
        assert match["records"][0]["pos"] == 98
        assert list(panel.iter_alleles(1, 100, 100, trim=True)) == rows[-1:]
        (exact,) = panel.iter_alleles(1, 100, 100)
        assert copies(exact, "a") == []


def test_independent_iterators_nested_lookups_and_mutation(data):
    with data as panel:
        expected = list(panel.iter_alleles("1"))
        first = panel.iter_alleles("1")
        second = panel.iter_alleles("chr1", 99)
        assert next(first) == expected[0]
        mutated = next(second)
        assert mutated == expected[2]
        r = mutated["samples"]["a"]["records"][0]
        r["alts"].clear()
        r["sample"]["GT"] = "0/0"
        assert panel.query(1, 120)["a"]["records"]
        assert next(second) == expected[3]
        assert list(first) == expected[1:]
        assert list(second) == expected[4:]
        pending = panel.iter_alleles("1")
        next(pending)
    assert list(pending) == []


def test_conflicting_trim_contexts_cannot_support_equivalence(tmp_path):
    paths = {
        "x": indexed(tmp_path, "a", ["1 3 . AC GC . PASS . GT 1/1"]),
        "y": indexed(tmp_path, "b", ["1 3 . AT GT . PASS . GT 1/1"]),
    }
    with Callsets(paths, genome_build="hg38") as panel:
        assert len(list(panel.iter_alleles())) == 2
        with pytest.raises(ValueError, match="Conflicting reference"):
            list(panel.iter_alleles(trim=True))


def test_region_validation(data):
    with data as panel:
        for kwargs in (
            dict(start=2),
            dict(chrom=1, start=0),
            dict(chrom=1, start=12, end=11),
            dict(chrom=1, end=2**31),
            dict(trim=1),
            dict(chrom=""),
        ):
            with pytest.raises(ValueError):
                list(panel.iter_alleles(**kwargs))


def test_changed_column_sources_do_not_complete_as_a_clean_empty_scan(tmp_path):
    path = indexed(
        tmp_path, "c", ["1 5 . C A . PASS . GT 1/1", "1 10 . T A . PASS . GT 1/0"]
    )
    with Callsets({"name": path}, genome_build="hg38") as panel:
        iterator = panel.iter_alleles()
        next(iterator)
        Path(str(path) + ".tbi").write_bytes(b"mutated")
        with pytest.raises(ValueError, match="changed"):
            list(iterator)


def test_two_enrolled_columns_keep_the_same_alt_indexes(tmp_path):
    f = indexed(
        tmp_path,
        "joint",
        [
            "chr2 100 . C T,G . PASS . GT:AD 2|2:0,0,9 ./1:0,7,.",
            "chr2 104 . T A . PASS . GT 0 1",
        ],
        names=("P", "Q"),
    )
    with Callsets(
        {"p": f, "q": f}, samples={"p": "P", "q": "Q"}, genome_build="hg38"
    ) as panel:
        rows = list(panel.iter_alleles())
        assert keys(rows) == [
            ("2", 100, "C", "G"),
            ("2", 100, "C", "T"),
            ("2", 104, "T", "A"),
        ]
        assert [copies(r, "p") for r in rows] == [[2], [0], [0]]
        assert [copies(r, "q") for r in rows] == [[None], [None], [1]]
        assert rows[0]["samples"]["q"]["sample_name"] == "Q"
        assert rows[1]["samples"]["q"]["records"][0]["sample"]["AD"] == "0,7,."


def test_allele_stream_and_point_links_agree_for_every_matching_record(data):
    with data as panel:
        for trim in (False, True):
            for allele in panel.iter_alleles(trim=trim):
                groups = panel.query(
                    allele["chrom"], allele["pos"], ref=allele["ref"], alt=allele["alt"]
                )
                for label, g in groups.items():
                    expected = [
                        (r["pos"], m["sample_alt_index"], m["copies"])
                        for r in g["records"]
                        for m in r["allele_links"]
                        if trim or m["basis"] == "exact"
                    ]
                    assert expected == [
                        (r["pos"], r["alt_index"], r["copies"])
                        for r in allele["samples"][label]["records"]
                    ]
