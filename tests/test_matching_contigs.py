"""A shared allele key requires compatible declarations for its contig."""

import pytest

from genomi import Callsets, GenotypePanel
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
    with (
        GenotypePanel(a, genome_build=BUILD) as first,
        GenotypePanel(b, genome_build=BUILD) as second,
    ):
        (block,) = GenotypePanel.align({"a": first, "b": second}, "M", shared=True)
        assert block.shared_samples == ("x", "y")
        assert block["a"].dosage().tolist() == block["b"].dosage().tolist() == [[1, 1]]
