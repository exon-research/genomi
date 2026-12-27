"""Indexed access and observation isolation when labels share a VCF."""

import pysam
import pytest

from genomi import Callsets
from tests.test_callsets import indexed


def test_many_columns_use_one_open_and_fetch_per_region(tmp_path, monkeypatch):
    names = [f"sample{i}" for i in range(96)]
    values = ["1|0", "./.", "0/0", "1"] * 24
    path = indexed(
        tmp_path, "cohort", ["1 12 . T C . PASS . GT " + " ".join(values)], names=names
    )
    opens = []
    regions = []

    class TracedFile(pysam.TabixFile):
        def __enter__(self):
            opens.append(self.filename)
            return super().__enter__()

        def fetch(self, *args, **kwargs):
            regions.append(args[:3])
            return super().fetch(*args, **kwargs)

    monkeypatch.setattr(pysam, "TabixFile", TracedFile)
    selection = dict(zip(reversed(names), names, strict=True))
    with Callsets(
        dict.fromkeys(selection, path), samples=selection, genome_build="GRCh38"
    ) as calls:
        point = calls.query("1", 12)
        assert [g["records"][0]["genotype"] for g in point.values()] == values
        joined = list(calls.join_sites([{"chrom": "1", "pos": 12}]))
        assert joined[0]["samples"] == point
        stream = list(calls.iter_alleles(1, 10, 15))
        assert [g["records"][0]["copies"] for g in stream[0]["samples"].values()] == [
            1,
            None,
            0,
            1,
        ] * 24
    assert len(opens) == 1
    assert regions == [("1", 11, 12), ("1", 11, 12), ("1", 9, 15)]


def test_interleaved_files_queries_and_independent_views(tmp_path):
    source = indexed(
        tmp_path,
        "joint",
        [
            "chr1 12 . A C,G . PASS . GT:DP 0|2:12 1/2:9",
            "chr1 12 . A C . PASS . GT 1 0/0",
            "chr1 25 . C A . PASS . GT 1/1 ./.",
        ],
        names=("A", "B"),
        csi=True,
    )
    other = indexed(tmp_path, "other", ["1 12 . A C . PASS . GT 0/1"])
    first, second = tmp_path / "early.bed", tmp_path / "late.bed"
    first.write_text("1\t11\t12\n")
    second.write_text("1\t23\t25\n")
    paths = {"b": source, "other": other, "a": source, "repeat": str(source)}
    samples = {"b": "B", "a": "A", "repeat": "B"}
    with Callsets(
        paths,
        samples=samples,
        beds={"b": first, "repeat": second},
        genome_build="GRCh38",
    ) as calls:
        assert [m["sample_name"] for m in calls.inputs.values()] == [
            "B",
            "Person",
            "A",
            "B",
        ]
        assert calls.inputs["b"]["bed_sha256"] != calls.inputs["repeat"]["bed_sha256"]
        stream = calls.iter_alleles()
        groups = next(stream)["samples"]
        assert list(groups) == list(paths)
        assert [[r["copies"] for r in g["records"]] for g in groups.values()] == [
            [1, 0],
            [1],
            [0, 1],
            [1, 0],
        ]
        assert groups["b"]["mask_overlap"] == "full"
        assert groups["repeat"]["mask_overlap"] == "none"
        groups["b"]["records"][0]["sample"].clear()
        assert groups["repeat"]["records"][0]["sample"]["DP"] == "9"
        nested = calls.iter_alleles("1", 25)
        assert next(nested)["samples"]["repeat"]["mask_overlap"] == "full"
        joined = list(
            calls.join_sites([{"chrom": 1, "pos": 12}, {"chrom": 1, "pos": None}])
        )
        assert list(joined[0]["samples"]) == list(paths)
        assert joined[0]["samples"] == calls.query(1, 12)
        assert [g["sample_name"] for g in joined[1]["samples"].values()] == [
            "B",
            "Person",
            "A",
            "B",
        ]
        assert list(nested) == []
        assert [(s["pos"], s["alt"]) for s in stream] == [(12, "G"), (25, "A")]


def test_every_repeated_column_is_validated(tmp_path):
    path = indexed(tmp_path, "cohort", ["1 14 . T C . PASS . GT 1 0"], names=("A", "B"))
    for samples in ({"first": "A"}, {"first": "A", "second": "C"}):
        with (
            pytest.raises(ValueError, match="sample"),
            Callsets(
                {"first": path, "second": path}, samples=samples, genome_build="GRCh38"
            ),
        ):
            pass


def test_distinct_paths_must_have_their_own_adjacent_index(tmp_path):
    path = indexed(tmp_path, "cohort", ["1 14 . T C . PASS . GT 1"])
    link = tmp_path / "link.vcf.gz"
    try:
        link.symlink_to(path)
    except OSError:
        pytest.skip("Symlinks unavailable")
    with (
        pytest.raises(ValueError, match="adjacent"),
        Callsets({"first": path, "second": link}, genome_build="GRCh38"),
    ):
        pass


def test_partial_joins_release_files_when_the_context_closes(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from genomi.active_genome_index import site_table

    source = indexed(tmp_path, "one", ["1 12 . T C . PASS . GT 1/0"])
    sites = tmp_path / "positions.tsv"
    sites.write_text("chrom\tpos\n1\t12\n1\t13\n")
    opened = []
    original = site_table.open_genomic_binary

    @contextmanager
    def observe(*args, **kwargs):
        with original(*args, **kwargs) as f:
            opened.append(f)
            yield f

    monkeypatch.setattr(site_table, "open_genomic_binary", observe)
    context = Callsets({"one": source}, genome_build="GRCh38")
    with context as panel:
        pending = [panel.join_sites(sites) for _ in range(4)]
        for join in pending:
            assert next(join)["samples"]["one"]["records"][0]["genotype"] == "1/0"
        assert len(opened) == 4 and all(not f.closed for f in opened)
        pending[0].close()
        assert opened[0].closed
    assert all(f.closed for f in opened)
    with context as panel:
        assert all(list(join) == [] for join in pending)
        assert len(list(panel.join_sites(sites))) == 2
    assert opened[-1].closed


@pytest.mark.parametrize("placeholder", ["<*>", "<NON_REF>"])
def test_short_reference_block_does_not_cover_a_neighboring_allele(
    tmp_path, placeholder
):
    path = indexed(
        tmp_path,
        "joint",
        [f"1 10 . AC AT,{placeholder} . PASS END=11 GT:LEN 0/0:1 1/1:. 0/0:2"],
        names=("short", "variant", "long"),
    )
    samples = {n: n for n in ("short", "variant", "long")}
    with Callsets(
        dict.fromkeys(samples, path), genome_build="GRCh38", samples=samples
    ) as calls:
        full = list(calls.iter_alleles(trim=True))
        assert full == list(calls.iter_alleles(1, 11, 11, trim=True))
        assert [(r["pos"], r["ref"], r["alt"]) for r in full] == [(11, "C", "T")]
        for row in (full[0], next(calls.iter_alleles())):
            assert [
                [r["copies"] for r in g["records"]] for g in row["samples"].values()
            ] == [[], [2], [0]]
        point = calls.query(1, 11, ref="C", alt="T")
        assert point["short"]["records"] == []
        joined = calls.query(1, 10, ref="AC", alt="AT")
        short = joined["short"]["records"][0]
        assert (short["end"], short["genotype"], short["allele_links"]) == (
            10,
            "0/0",
            [],
        )
        assert joined["long"]["records"][0]["allele_links"][0]["copies"] == 0


@pytest.mark.parametrize("fields", ["\t0/1\t0/0", "GT\t\t0/0"])
def test_empty_column_is_not_a_missing_genotype(tmp_path, fields):
    path = tmp_path / "empty.vcf"
    path.write_text(
        "##fileformat=VCFv4.3\n##reference=GRCh38\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tA\tB\n"
        f"1\t10\t.\tC\tG\t.\tPASS\t.\t{fields}\n"
    )
    vcf = pysam.tabix_index(str(path), preset="vcf")
    with Callsets(
        {"a": vcf, "b": vcf}, samples={"a": "A", "b": "B"}, genome_build="GRCh38"
    ) as panel:
        with pytest.raises(ValueError, match="nonempty"):
            panel.query("1", 10)
        with pytest.raises(ValueError, match="nonempty"):
            list(panel.join_sites([{"chrom": "1", "pos": 10}]))
        with pytest.raises(ValueError, match="nonempty"):
            list(panel.iter_alleles())


@pytest.mark.parametrize("alt", ["<*>", "<NON_REF>", "G,<NON_REF>", "G,<*>"])
def test_missing_call_with_explicit_length_keeps_its_own_span(tmp_path, alt):
    path = indexed(
        tmp_path,
        "mixed",
        [f"1 10 . T {alt} . PASS END=60 GT:LEN ./.:2 0/0:51"],
        names=("missing", "other"),
    )
    samples = {n: n for n in ("missing", "other")}
    with Callsets(
        dict.fromkeys(samples, path), samples=samples, genome_build="GRCh38"
    ) as calls:
        record = calls.query("1", 11)["missing"]["records"][0]
        assert record["end"] == 11 and record["allele_counts"] is None
        row = next(calls.join_sites([{"chrom": "1", "pos": 12}]))
        assert row["samples"]["missing"]["records"] == []
        assert row["samples"]["other"]["records"][0]["end"] == 60
