"""A shared allele key requires compatible declarations for its contig."""

import pytest

from genomi import Callsets, GenotypePanel
from genomi.runtime.primary_sequences import PRIMARY
from tests.test_allele_intersection import write

BUILD = "GRCh37"
M5 = "0123456789abcdef" * 2
OTHER = "123456789abcdef0" * 2


def source(tmp_path, name, chrom, attrs, *, sites=False):
    metadata = f"##contig=<ID={chrom}{attrs}>\n"
    rows = [f"{chrom} 7250 . A T . PASS .", "1 3 . C G . PASS ."]
    return write(
        tmp_path,
        name,
        rows if sites else [row + " GT 1 0/1" for row in rows],
        samples=() if sites else ("x", "y"),
        build=BUILD,
        metadata=metadata,
    )


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (",length=16571", ",length=16569"),
        (",length=16571", f",M5={PRIMARY[BUILD]['MT'][1].upper()}"),
        (f",length=16569,md5={M5}", f",length=16569,M5={OTHER}"),
        (f",md5={M5}", f",md5={OTHER}"),
    ],
)
def test_conflicting_references_are_not_shared_alleles(tmp_path, left, right):
    a = source(tmp_path, "a", "chrM", left)
    b = source(tmp_path, "b", "MT", right)
    sites = source(tmp_path, "sites", "M", right, sites=True)
    bare = source(tmp_path, "bare", "chrMT", "", sites=True)
    with Callsets({"a": a}, samples={"a": "x"}, genome_build=BUILD) as calls:
        with pytest.raises(ValueError, match="contig"):
            next(calls.match_alleles(sites, "MT"))
        for join in (calls.join_sites, calls.base_calls):
            with pytest.raises(ValueError, match="contig"):
                next(join(sites))
        assert next(calls.base_calls(bare))["alt_copies"] == 1
        assert next(calls.match_alleles(bare, "MT"))["pos"] == 7250
        assert next(calls.match_alleles(sites, 1))["alt"] == "G"
    with Callsets(
        {"a": a, "b": b}, samples={"a": "x", "b": "y"}, genome_build=BUILD
    ) as calls:
        for scan in (calls.match_alleles(bare, "M"), calls.iter_alleles("chrMT")):
            with pytest.raises(ValueError, match="contig"):
                next(scan)
        groups = calls.query("MT", 7250)
        assert [g["records"][0]["genotype"] for g in groups.values()] == ["1", "0/1"]
        with pytest.raises(ValueError, match="contig"):
            next(calls.join_sites([{"chrom": "MT", "pos": 7250, "ref": "A", "alt": "T"}]))
        assert next(calls.iter_alleles(1))["alt"] == "G"
    with (
        GenotypePanel(a, genome_build=BUILD) as first,
        GenotypePanel(b, genome_build=BUILD) as second,
    ):
        panels = {"a": first, "b": second}
        for join in ("inner", "outer"):
            with pytest.raises(ValueError, match="contig"):
                next(GenotypePanel.align(panels, "chrM", join=join))
        assert next(GenotypePanel.align(panels, 1)).pos.tolist() == [3]
        assert next(first.batches("MT")).pos.tolist() == [7250]


@pytest.mark.parametrize("digest", [PRIMARY["GRCh37"]["1"][1], PRIMARY["GRCh38"]["2"][1]])
def test_known_checksum_must_match_build_and_contig_without_lengths(tmp_path, digest):
    row = "1 20 . A G . PASS ."
    meta = f"##contig=<ID=chr1,M5={digest}>\n"
    a = write(tmp_path, "a", [row + " GT 1/1"], samples=("s",))
    b = write(tmp_path, "b", [row + " GT 0/1"], samples=("s",), metadata=meta)
    sites = write(tmp_path, "sites", [row], metadata=meta)
    with Callsets({"a": a}, genome_build="38") as calls:
        for join in (calls.join_sites, calls.base_calls, calls.match_alleles):
            with pytest.raises(ValueError, match="contig"):
                next(join(sites))
    with Callsets({"a": a, "b": b}, genome_build="38") as calls:
        with pytest.raises(ValueError, match="contig"):
            next(calls.iter_alleles())
    with GenotypePanel(a, genome_build="38") as first, GenotypePanel(b, genome_build="38") as second:
        with pytest.raises(ValueError, match="contig"):
            next(GenotypePanel.align({"a": first, "b": second}, "1"))


@pytest.mark.parametrize("length,ref,alt,info", [
    (10, "A", "G", "."),
    (20, "AA", "G", "."),
    (20, "A", "G,<DEL>", "END=21"),
    (20, "A", "G,?", "."),
])
def test_validate_the_whole_site_before_joining_an_allele(tmp_path, length, ref, alt, info):
    sample = write(tmp_path, "sample", ["1 20 . A G . PASS . GT 1/1"], samples=("s",))
    sites = write(tmp_path, "sites", [f"1 20 . {ref} {alt} . PASS {info}"],
                  metadata=f"##contig=<ID=chr1,length={length}>\n")
    with Callsets({"a": sample}, genome_build="38") as calls:
        for join in (calls.join_sites, calls.base_calls, calls.match_alleles):
            with pytest.raises(ValueError):
                list(join(sites))


def test_tabular_sites_check_bounds_and_each_allele(tmp_path):
    sample = write(tmp_path, "sample", ["1 20 . A G . PASS . GT 1/1"], samples=("s",))
    path = tmp_path / "sites.tsv"
    path.write_text("##contig=<ID=chr1,length=19>\nchrom\tpos\tref\talt\n1\t20\tA\tG\n")
    with Callsets({"a": sample}, genome_build="38") as calls:
        for sites in (path, [{"chrom": "1", "pos": 20, "ref": "A", "alt": "G,?"}]):
            with pytest.raises(ValueError):
                next(calls.join_sites(sites))


def test_compatible_aliases_and_partial_contig_declarations(tmp_path):
    a = source(tmp_path, "a", "chrM", f",length=16571,md5={M5}")
    b = source(tmp_path, "b", "MT", f',M5="{M5.upper()}"')
    sites = source(tmp_path, "sites", "chrMT", ",length=016571", sites=True)
    with Callsets(
        {"a": a, "b": b}, samples={"a": "x", "b": "y"}, genome_build=BUILD
    ) as calls:
        (row,) = calls.match_alleles(sites, "M")
        assert [g["records"][0]["copies"] for g in row["samples"].values()] == [1, 1]
        assert next(calls.iter_alleles("MT"))["samples"] == row["samples"]
        assert next(calls.join_sites(sites))["samples"]["a"]["records"][0]["allele_links"][0]["copies"] == 1
    with (
        GenotypePanel(a, genome_build=BUILD) as first,
        GenotypePanel(b, genome_build=BUILD) as second,
    ):
        (block,) = GenotypePanel.align({"a": first, "b": second}, "M", shared=True)
        assert block.shared_samples == ("x", "y")
        assert block["a"].dosage().tolist() == block["b"].dosage().tolist() == [[1, 1]]
