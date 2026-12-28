"""Intersections of independent indexed inputs with caller-controlled sample selection."""

from __future__ import annotations

from pathlib import Path

import pysam
import pytest

from genomi import Callsets


def write(tmp, name, rows, *, samples=(), build="GRCh38", csi=False, metadata=""):
    path = tmp / (name + ".vcf")
    suffix = ["FORMAT", *samples] if samples else []
    columns = "#CHROM POS ID REF ALT QUAL FILTER INFO".split() + suffix
    path.write_text(
        "##fileformat=VCFv4.2\n##reference="
        + build
        + "\n"
        + metadata
        + "\t".join(columns)
        + "\n"
        + "".join("\t".join(row.split()) + "\n" for row in rows),
        encoding="utf-8",
    )
    return Path(pysam.tabix_index(str(path), preset="vcf", csi=csi))


@pytest.fixture
def files(tmp_path):
    sample = write(
        tmp_path,
        "sample",
        [
            "chr2 5 v1 A T,C 10 q10 . GT:AD:FT 2/2:1,2,3:PASS ./1:1,2,3:low",
            "chr2 5 v2 A T 30 . . GT 0/1 1/1",
            "chr2 11 v3 AT AG 20 PASS . GT 1/1 0/0",
            "chr2 20 v4 A <NON_REF> . PASS END=22 GT 0/0 0/0",
            "chr3 6 v5 TC T . PASS . GT 0/1 1/1",
            "chrMT 11 v6 C G . PASS . GT 1 0",
        ],
        samples=("first", "second"),
    )
    annotation = write(
        tmp_path,
        "sites",
        [
            "2 4 a C T 10 PASS .",
            "2 5 b A T,g,c . . TEXT=β;F=1,2,3",
            "2 5 c A T 88 low .",
            "2 5 d G T . . .",
            "2 12 e T G . . .",
            "2 21 f T C . . .",
            "3 6 g TC T . PASS .",
            "4 6 h C T . . .",
            "M 11 i C G . PASS .",
        ],
        csi=True,
    )
    other = write(
        tmp_path, "other", ["2 5 v7 A C . PASS . GT 0/1"], samples=("person",)
    )
    mask = tmp_path / "callable.bed"
    mask.write_text("2\t3\t7\n3\t5\t6\n")
    return sample, annotation, other, mask


def test_records_same_as_allele_sweep_with_original_annotation_order(files):
    sample, annotation, other, mask = files
    with Callsets(
        {"a": sample, "b": sample, "c": other},
        samples={"a": "first", "b": "second"},
        genome_build="GRCh38",
        beds={"a": mask},
    ) as calls:
        rows = list(calls.match_alleles(annotation))
        expected = [
            r
            for r in calls.iter_alleles()
            if r["pos"] == 5 or r["chrom"] in ("3", "MT")
        ]
        assert [
            {k: v for k, v in row.items() if k != "sites"} for row in rows
        ] == expected
        assert [(r["chrom"], r["pos"], r["alt"]) for r in rows] == [
            ("2", 5, "C"),
            ("2", 5, "T"),
            ("3", 6, "T"),
            ("MT", 11, "G"),
        ]
        first, second, third, fourth = rows
        assert first["sites"] == [
            {
                "chrom": "2",
                "pos": 5,
                "id": "b",
                "ref": "A",
                "alt": "T,g,c",
                "alt_index": 3,
                "qual": ".",
                "filter": ".",
                "info_raw": "TEXT=β;F=1,2,3",
            }
        ]
        assert [(s["id"], s["filter"], s["alt_index"]) for s in second["sites"]] == [
            ("b", ".", 1),
            ("c", "low", 1),
        ]
        assert [
            (s["copies"], s["filter"]) for s in second["samples"]["a"]["records"]
        ] == [(0, "q10"), (1, ".")]
        assert [s["copies"] for s in second["samples"]["b"]["records"]] == [None, 2]
        assert first["samples"]["a"]["records"][0]["sample"]["AD"] == "1,2,3"
        assert first["samples"]["a"]["records"][0]["copies"] == 2
        assert third["samples"]["c"]["reason"] == "contig_not_indexed"
        assert fourth["samples"]["a"]["records"][0]["copies"] == 1
        assert list(calls.match_alleles(annotation, "chr2", 5, 5)) == rows[:2]
        assert list(calls.match_alleles(annotation, 2, 6, 22)) == []
        assert list(calls.match_alleles(annotation, "chr3", 7, 7)) == []
        assert list(calls.match_alleles(annotation, "4")) == []
        assert list(calls.match_alleles(annotation, "chrM")) == [fourth]


def test_live_independent_cursors_keep_mutable_fields_private(files):
    sample, annotation, *_ = files
    with Callsets({"a": sample}, samples={"a": "second"}, genome_build="GRCh38") as c:
        x = c.match_alleles(annotation)
        one = next(x)
        one["samples"]["a"]["records"][0]["sample"]["FT"] = "overwritten"
        one["sites"][0]["id"] = "overwritten"
        assert c.query("2", 5)["a"]["records"][0]["sample"]["FT"] == "low"
        y = c.match_alleles(annotation, 2)
        two = list(y)
        assert two[1] == next(x)
        assert two[1]["sites"][0]["id"] == "b"
        assert two[1]["samples"]["a"]["records"][0]["sample"]["FT"] == "low"
    assert list(x) == []


@pytest.mark.parametrize("which", ["vcf", "tbi", "catalogue", "csi"])
def test_changed_pair_blocks_buffered_hits(files, which):
    sample, annotation, *_ = files
    with Callsets({"s": sample}, genome_build="hg38", samples={"s": "first"}) as c:
        hits = c.match_alleles(annotation)
        assert next(hits)["alt"] == "C"
        path = {
            "vcf": sample,
            "tbi": Path(str(sample) + ".tbi"),
            "catalogue": annotation,
            "csi": Path(str(annotation) + ".csi"),
        }[which]
        path.touch()
        with pytest.raises(ValueError, match="changed"):
            next(hits)


def test_input_scope_and_bounds(tmp_path, files):
    sample, annotation, *_ = files
    different = write(tmp_path, "other_build", ["2 5 . A C . . ."], build="GRCh37")
    short = write(
        tmp_path, "short", ["3 6 . TC T . . ."], metadata="##contig=<ID=3,length=6>\n"
    )
    with Callsets({"a": sample}, genome_build="hg38", samples={"a": "first"}) as c:
        with pytest.raises(ValueError, match="sites-only"):
            list(c.match_alleles(sample))
        with pytest.raises(ValueError, match="genome build|assembly"):
            list(c.match_alleles(different))
        with pytest.raises(ValueError, match="span"):
            list(c.match_alleles(short))
        for args in ((None, 2, 4), ("2", 0, 4), ("3", 5, 3), (True, 1, None)):
            with pytest.raises(ValueError):
                list(c.match_alleles(annotation, *args))
    with pytest.raises(ValueError, match="FORMAT"):
        with Callsets({"a": annotation}, genome_build="GRCh38"):
            pass
