"""Explicit local inputs, complete sample fields and a separate label for every caller."""

from __future__ import annotations

import gzip
from pathlib import Path

import pysam
import pytest

from genomi import Callsets


def indexed(
    root: Path, name: str, rows, *, names=("Person",), csi=False, build="GRCh38"
):
    path = root / (name + ".vcf")
    path.write_text(
        "##fileformat=VCFv4.2\n##reference=" + build + "\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t"
        + "\t".join(names)
        + "\n"
        + "".join("\t".join(row.split()) + "\n" for row in rows)
    )
    return Path(pysam.tabix_index(str(path), preset="vcf", csi=csi))


@pytest.fixture
def local(tmp_path):
    first = indexed(
        tmp_path,
        "a",
        [
            "chr1 101 ext ATCC A 12 PASS . GT:AD 0/1:30,20",
            "chr1 104 i C T,G . PASS K=3 GT:AD:PS 0|2:13,0,17:4",
            "chr1 104 . C T 5 q10 . GT:FT 1/1:q10",
            "chr1 111 . C G . PASS . GT ./1",
            "chr1 130 . TAG TCG . PASS . GT 1/1",
            "chr1 200 . T <NON_REF> . PASS END=210 GT:DP 0/0:15",
            "chr1 212 . T <DEL> . PASS END=230 GT 0/0",
            "chrM 6 . G A . PASS . GT 1",
        ],
    )
    second = indexed(
        tmp_path,
        "b",
        [
            "1 104 . C G . PASS . GT:AD 0/1:15,12",
            "1 116 . A C . PASS . GT 1/1",
        ],
        csi=True,
    )
    bed = tmp_path / "a.bed"
    bed.write_text("1\t103\t104\nchr1\t102\t103\n1\t102\t104\n1\t104\t105\n")
    return {"a": first, "b": second}, {"a": bed}


def test_parallel_labels_allele_order_and_intersection(local):
    paths, beds = local
    with Callsets(paths, beds=beds, genome_build="hg38") as panel:
        assert panel.inputs["b"]["index_type"] == "csi"
        assert (
            panel.inputs["a"]["genome_build"]
            == panel.inputs["a"]["header_build"]
            == "GRCh38"
        )
        assert len(panel.inputs["a"]["bed_sha256"]) == 64
        groups = panel.query(1, 104, ref="C", alt="g,t")
        assert list(groups) == ["a", "b"]
        a, b = groups.values()
        assert a["mask_overlap"] == "full"
        assert a["sample_name"] == b["sample_name"] == "Person"
        span, phased, failed = a["records"]
        assert (span["mask_overlap"], span["mask_covered_bases"]) == ("partial", 2)
        assert span["allele_links"] == []
        assert phased["allele_counts"] == [1, 0, 1]
        assert phased["sample"] == {"GT": "0|2", "AD": "13,0,17", "PS": "4"}
        assert phased["info_raw"] == "K=3"
        assert phased["allele_links"] == [
            {"site_alt_index": 2, "sample_alt_index": 1, "basis": "exact", "copies": 0},
            {"site_alt_index": 1, "sample_alt_index": 2, "basis": "exact", "copies": 1},
        ]
        assert failed["filter"] == failed["sample"]["FT"] == "q10"
        assert failed["allele_links"][0]["copies"] == 2
        assert b["records"][0]["allele_counts"] == [1, 1]
        assert panel.query(1, 104, 105)["a"]["mask_covered_bases"] == 2
        assert panel.query(1, 105)["a"]["coverage_state"] == "in_scope_empty"
        assert panel.query("MT", 6)["b"]["reason"] == "contig_not_indexed"
        assert panel.query("chrMT", 6)["a"]["records"][0]["allele_counts"] == [0, 1]


def test_incomplete_dosage_reference_blocks_and_trimmed_equivalence(local):
    with Callsets(local[0], genome_build="GRCh38") as panel:
        partial = panel.query("1", 111, ref="C", alt="G")["a"]["records"][0]
        assert partial["allele_counts"] is None
        assert partial["allele_links"][0]["copies"] is None
        match = panel.query("1", 131, ref="A", alt="C")["a"]["records"][0]
        assert match["allele_links"][0]["basis"] == "trimmed"
        assert (
            panel.query("1", 131, ref="AT", alt="CT")["a"]["records"][0]["allele_links"]
            == []
        )
        assert (
            panel.query("1", 210)["a"]["records"][0]["span_basis"]
            == "vcf_reference_block"
        )
        assert panel.query(1, 212)["a"]["records"][0]["end"] == 212
        assert panel.query(1, 213)["a"]["records"] == []


def test_multi_sample_input_requires_explicit_selection(tmp_path):
    path = indexed(
        tmp_path, "both", ["1 1 . A C . PASS . GT 0/1 1/1"], names=("A", "B")
    )
    for options in ({}, {"samples": {"v": "missing"}}, {"samples": {"typo": "B"}}):
        with (
            pytest.raises(ValueError),
            Callsets({"v": path}, genome_build="hg38", **options),
        ):
            pass
    with Callsets(
        {"x": path, "y": path}, samples={"x": "B", "y": "A"}, genome_build="hg38"
    ) as reads:
        pair = reads.query(1, 1)
        assert [
            (g["sample_name"], g["records"][0]["genotype"]) for g in pair.values()
        ] == [("B", "1/1"), ("A", "0/1")]


def test_mapping_generator_and_file_are_interchangeable(local, tmp_path):
    data = [
        {"contig": "1", "anchor": x, "tag": "α"} for x in (116, 110, 104, None, 104)
    ]
    mapping = {"chrom": "contig", "pos": "anchor"}
    file = tmp_path / "sites.gz"
    with gzip.open(file, "wt") as stream:
        stream.write("#genome_build=GRCh38\ncontig\tanchor\ttag\n")
        for row in data:
            stream.write("1\t" + str(row["anchor"] or "") + "\tα\n")
    with Callsets(local[0], genome_build="GRCh38", beds=local[1]) as panel:
        all_rows = list(panel.join_sites(iter(data), columns=mapping))
        assert list(panel.join_sites(file, columns=mapping)) == all_rows
        assert all_rows[3]["samples"]["b"]["reason"] == "missing_coordinates"
        assert all_rows[0]["samples"]["a"]["records"] == []
        assert all_rows[0]["samples"]["b"]["records"][0]["genotype"] == "1/1"
        keep = list(panel.join_sites(file, columns=mapping, overlaps_only=True))
        assert [row["site_number"] for row in keep] == [1, 3, 5]
        assert keep[1]["site"] == {"contig": "1", "anchor": "104", "tag": "α"}


def test_assembly_and_changed_inputs(local):
    paths, beds = local
    with pytest.raises(ValueError), Callsets(paths, genome_build="GRCh37"):
        pass
    beds["a"].write_text("track db=hg19\n1\t100\t101\n")
    with pytest.raises(ValueError), Callsets(paths, genome_build="hg38", beds=beds):
        pass
    with Callsets(paths, genome_build="GRCh38") as panel:
        with pytest.raises(RuntimeError), panel:
            pass
        for p in (0, -1, 2**31, None):
            with pytest.raises(ValueError):
                panel.query(1, p)
        with pytest.raises(ValueError):
            panel.query(1, 101, ref="G")
        with pytest.raises(ValueError):
            list(panel.join_sites([{"chr": 1}], columns={"chrom": "chr"}))
        pending = panel.join_sites([{"chrom": 1, "pos": 104}, {"chrom": 1, "pos": 116}])
        next(pending)
    with pytest.raises(RuntimeError):
        panel.query(1, 104)
    with panel:
        with pytest.raises(RuntimeError):
            next(pending)
        Path(str(paths["a"]) + ".tbi").write_bytes(b"not an index")
        with pytest.raises(ValueError, match="changed"):
            panel.query(1, 104)


@pytest.mark.parametrize(
    ("declaration", "other_build"),
    [
        ("GRCh37p13", "GRCh38"),
        ("mm10", "GRCh38"),
        ("GCF_000001405.25", "GRCh38"),
        ("GCA_000001405.15", "GRCh37"),
        ("GRCh37d5", "GRCh38"),
        ("GRCh37lite", "GRCh38"),
        ("file:///data/GRCh38DH.fa", "GRCh37"),
        ("ref.fa\n##contig=<ID=1,assembly=GRCh37p13>", "GRCh38"),
    ],
)
def test_unambiguous_assembly_names(tmp_path, declaration, other_build):
    path = indexed(tmp_path, "a", ["1 10 . G C . PASS . GT 0/1"], build=declaration)
    with pytest.raises(ValueError), Callsets({"a": path}, genome_build=other_build):
        pass


def test_build_declarations_outside_vcf_and_missing_ends(local, tmp_path):
    paths, beds = local
    for line in (
        "##reference=hg19",
        "#genome-build=hg19",
        "#genome=hg19",
        "browser db=hg19",
    ):
        beds["a"].write_text(f"{line}\n1\t103\t104\n")
        with pytest.raises(ValueError), Callsets(paths, genome_build="hg38", beds=beds):
            pass
    with Callsets(paths, genome_build="hg38") as panel:
        with pytest.raises(AttributeError):
            panel.genome_build = "GRCh37"
        row = {"chrom": "1", "pos": 104, "genome_build": "GRCh37"}
        f = tmp_path / "panel.tsv"
        f.write_text("chrom\tpos\tassembly\n1\t104\tGRCh37p13\n")
        for sites in ([row], f):
            with pytest.raises(ValueError):
                list(panel.join_sites(sites))
        row.update(genome_build="GRCh38.p14", end=None)
        group = next(panel.join_sites([row]))["samples"]["a"]
        assert group["reason"] == "missing_coordinates"
        del row["end"]
        assert len(next(panel.join_sites([row]))["samples"]["a"]["records"]) == 3


def test_trimmed_comparison_retains_zero_count_without_creating_a_reference_run(
    tmp_path,
):
    columns = ("zero", "one", "two", "missing", "partial")
    path = indexed(
        tmp_path,
        "a",
        ["1 900 . AC AT . PASS END=902 GT 0/0 1/0 1/1 ./. 0/."],
        names=columns,
    )
    with Callsets(
        dict.fromkeys(columns, path),
        samples={s: s for s in columns},
        genome_build="GRCh38",
    ) as panel:
        site = {"chrom": 1, "pos": 901, "ref": "C", "alt": "T"}
        groups = next(panel.join_sites([site], overlaps_only=True))["samples"]
        records = [g["records"][0] for g in groups.values()]
        assert [r["allele_links"][0]["copies"] for r in records] == [
            0,
            1,
            2,
            None,
            None,
        ]
        assert records[0]["span_basis"] == "literal_ref_allele"
        assert panel.query(1, 902)["zero"]["records"] == []


def test_mixed_alt_spans_ignore_uncalled_symbolic_alleles(tmp_path):
    path = indexed(
        tmp_path,
        "a",
        ["1 10 . T G,<DEL>,<DUP> . PASS END=50;SVLEN=.,40,20 GT 0/1 0/2 3/3"],
        names=("A", "B", "C"),
    )
    mask = tmp_path / "mask.bed"
    mask.write_text("chr1\t9\t10\n")
    with Callsets(
        dict.fromkeys("ABC", path),
        samples={k: k for k in "ABC"},
        beds={"A": mask},
        genome_build="GRCh38",
    ) as panel:
        anchored = [g["records"][0] for g in panel.query(1, 10).values()]
        assert [row["end"] for row in anchored] == [10, 50, 30]
        assert anchored[0]["mask_overlap"] == "full"
        assert [bool(g["records"]) for g in panel.query("chr1", 40).values()] == [
            False,
            True,
            False,
        ]


def test_contig_aliases_keep_literal_names_separate(tmp_path):
    from genomi.coordinates import chromosome_aliases, chromosome_key

    for name in ("chr1", "1", "chrM", "MT", "chrchr1", "chrchrM", "chr", "chrUn_7"):
        key = chromosome_key(name)
        assert chromosome_key(key) == key
        for alias in chromosome_aliases(name):
            assert chromosome_key(alias) == key
            assert set(chromosome_aliases(alias)) == set(chromosome_aliases(name))
    path = indexed(
        tmp_path, "source",
        ["chr1 100 . A G . PASS . GT 0/1", "chrchr1 100 . G T . PASS . GT 1/1"],
    )
    with Callsets({"a": path}, genome_build="GRCh38") as panel:
        for name, gt in [("chr1", "0/1"), ("1", "0/1"), ("chrchr1", "1/1")]:
            (record,) = panel.query(name, 100)["a"]["records"]
            assert record["genotype"] == gt
        observed = [g["chrom"] for g in panel.iter_alleles("chrchr1", 100, 100)]
        assert observed == ["chrchr1"]


def test_contig_aliases_share_one_window_limit(tmp_path):
    for length in (16569, 16570):
        path = indexed(
            tmp_path, str(length), ["chrM 16569 . A G . PASS . GT 1/0"],
            build=f"GRCh38\n##contig=<ID=MT,length=16569>\n##contig=<ID=chrM,length={length}>",
        )
        panel = Callsets({"a": path}, genome_build="GRCh38")
        if length == 16569:
            with panel:
                assert panel.query("MT", 16569)["a"]["coverage_state"] == "data_returned"
                group = panel.query("MT", 16569, 16570)["a"]
                assert group["reason"] == "outside_declared_contig"
                assert group["records"][0]["chrom"] == "chrM"
        else:
            with pytest.raises(ValueError, match="conflicting VCF contig lengths"), panel:
                pass


def test_explicit_contig_limits_and_suspect_index_pair(tmp_path):
    import os

    path = indexed(
        tmp_path,
        "a",
        ["1 10 . G C . PASS . GT 0/1"],
        build="GRCh38\n##contig=<ID=1,length=248956422>",
    )
    panel = Callsets({"a": path}, genome_build="hg38")
    with panel:
        inside = panel.query(1, 248956422)["a"]
        outside = panel.query(1, 248956423)["a"]
        assert inside["coverage_state"] == "in_scope_empty"
        assert outside["coverage_state"] == "out_of_scope_for_input"
        assert outside["reason"] == "outside_declared_contig"
    os.utime(str(path) + ".tbi", (1, 1))
    with pytest.raises(ValueError, match="older"), panel:
        pass
    with Callsets({"a": path}, genome_build="hg38", allow_older_index=True) as approved:
        assert approved.inputs["a"]["index_older_than_vcf"]


@pytest.mark.parametrize("placeholder", ["<NON_REF>", "<*>"])
def test_mixed_reference_blocks_are_specific_to_one_sample(tmp_path, placeholder):
    f = indexed(
        tmp_path,
        "joint",
        [
            f"1 10 . A G,{placeholder} . PASS END=40 GT:LEN 0/0:21 0/1:. 0/0:.",
            f"1 100 . G A,{placeholder} . PASS . GT:LEN 0/0:7 0/1:. 0/0:.",
        ],
        names=("A", "B", "C"),
    )
    samples = {x: x for x in "ABC"}
    with Callsets(
        dict.fromkeys(samples, f), genome_build="GRCh38", samples=samples
    ) as calls:
        start = calls.query(1, 10)
        assert [s["records"][0]["end"] for s in start.values()] == [30, 10, 10]
        assert start["A"]["records"][0]["span_basis"] == "vcf_reference_block"
        assert start["C"]["records"][0]["span_basis"] == "reference_anchor_only"
        overlapping = calls.query(1, 30)
        assert [bool(s["records"]) for s in overlapping.values()] == [
            True,
            False,
            False,
        ]
        assert calls.query(1, 31)["A"]["records"] == []
        assert calls.query(1, 100)["A"]["records"][0]["end"] == 106


@pytest.mark.parametrize("info", ["END=30", "END=30;SVLEN=20,20"])
def test_legacy_copy_number_ids_remain_visible_past_the_anchor(tmp_path, info):
    f = indexed(
        tmp_path,
        "cn",
        [f"1 10 . A <CN0>,<CN3> . PASS {info} GT 1/2 2/2 0/0"],
        names=("A", "B", "C"),
    )
    samples = {x: x for x in "ABC"}
    with Callsets(
        dict.fromkeys(samples, f), samples=samples, genome_build="GRCh38"
    ) as calls:
        results = calls.query(1, 25)
        assert [bool(s["records"]) for s in results.values()] == [True, True, False]
        assert results["A"]["records"][0]["allele_counts"] == [0, 1, 1]
        assert calls.query(1, 31)["B"]["records"] == []


@pytest.mark.parametrize("replace", ["vcf", "index"])
def test_buffered_alleles_check_source_pair_on_resume(tmp_path, replace):
    f = indexed(
        tmp_path, "old", ["1 1 . A G,T . PASS . GT 0/2", "1 2 . T C . PASS . GT 1/1"]
    )
    new = indexed(
        tmp_path, "new", ["1 1 . A G,T . PASS . GT 0/1", "1 2 . T C . PASS . GT 0/0"]
    )
    with Callsets({"a": f}, genome_build="GRCh38") as calls:
        stream = calls.iter_alleles(1)
        assert next(stream)["alt"] == "G"
        if replace == "vcf":
            new.replace(f)
        else:
            Path(str(new) + ".tbi").replace(Path(str(f) + ".tbi"))
        with pytest.raises(ValueError, match="changed"):
            next(stream)
