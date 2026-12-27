"""Selected panel records keep exact columns, alleles, filters and missing calls."""

import csv
import hashlib
import json

import numpy as np
import pytest

from genomi import Callsets, GenotypePanel
from tests.test_callsets import indexed


@pytest.fixture(params=[True, False])
def source(tmp_path, request):
    return indexed(
        tmp_path,
        "positions",
        [
            "1 2 x A <DEL> . . END=70123 GT 0/1 ./.",
            "1 12 a T G,A 76 PASS . GT:DP 1|2:14 0/1:8",
            "1 12 b T C 82 q10 . GT:DP 1/0:13 0/.:8",
            "1 90 c A G . PASS . GT 1/1 0/0",
            "1 70000 d C G . PASS . GT . 1",
            "chr1 70000 e A C . PASS . GT:DP 0/0:3 0/0:2",
            "chrMT 45 f T A . PASS . GT:DP 1:20 .:.",
            "chrUn 6 g G A . PASS . GT ./. 0/0",
        ],
        names=("A", "B"),
        csi=request.param,
    )


def identifiers(batches):
    return [name for b in batches for name in b.ids.tolist()]


def test_unsorted_duplicate_positions_aliased_contigs_and_long_overlap(source):
    with GenotypePanel(source, genome_build="GRCh38", samples=["B", "A"]) as p:
        positions = np.array([70000, 12, 12, 8, 8], dtype=np.uint32)
        result = list(p.batches(1, positions=positions, batch_size=3))
        assert [b.chrom for b in result] == ["1", "chr1"]
        assert identifiers(result) == ["a", "b", "d", "e"]
        assert result[0].samples == ("B", "A")
        assert result[0].gt.tolist() == [
            [[0, 1], [1, 2]],
            [[0, -1], [1, 0]],
            [[1, -2], [-1, -2]],
        ]
        assert result[0].filters.tolist() == ["PASS", "q10", "PASS"]
        assert result[0].dosage(2)[0].tolist() == [0, 1]
        assert np.isnan(result[0].dosage(1)[1, 0])
        assert result[0].phased[0, 1]
        assert identifiers(p.batches(1, positions=[2, 70000], batch_size=1)) == [
            "x",
            "d",
            "e",
        ]
        assert list(p.batches("1", positions=[3, 60000])) == []
        assert list(p.batches("missing", positions=[12])) == []


def test_mapping_and_generators_use_index_order_and_one_snapshot(source, tmp_path):
    with GenotypePanel(source, genome_build="GRCh38") as p:
        sites = {
            "MT": [45],
            "1": [12, 12],
            "chr1": (x for x in [70000, 8]),
            "absent": [55],
        }
        with p.arrays(
            workspace=tmp_path, positions=sites, numeric_fields=["DP"], batch_size=1
        ) as out:
            receipt = json.loads((out / "manifest.json").read_text())["selection"][
                "positions"
            ]
            expected = b"1\t8\n1\t12\n1\t70000\nMT\t45\nabsent\t55\n"
            assert receipt == {
                "basis": "one_based_vcf_pos",
                "count": 5,
                "sha256": hashlib.sha256(expected).hexdigest(),
            }
            records = list(
                csv.DictReader(
                    (out / "records.tsv").read_text().splitlines(), delimiter="\t"
                )
            )
            assert [r["id"] for r in records] == ["a", "b", "d", "e", "f"]
            assert np.load(out / "gt.npy").shape == (5, 2, 2)
            assert np.load(out / "gt.npy")[-1].tolist() == [[1, -2], [-1, -2]]
        assert not out.exists()
        with p.arrays("M", workspace=tmp_path, positions=iter([45, 45])) as second:
            assert np.load(second / "gt.npy").tolist() == [[[1], [-1]]]
        assert identifiers(
            p.batches(positions={"chrUn": [6], "chrM": [45], 1: [90]})
        ) == ["c", "f", "g"]
        assert list(p.batches(positions={})) == []
        assert list(p.batches(1, positions=[])) == []


def test_filter_before_decoding_sample_columns(tmp_path):
    f = indexed(
        tmp_path,
        "gt",
        [
            "1 21 before C G . . . GT 1/0",
            "1 22 broken C G . . . GT 9/9",
            "1 23 after C G . . . GT 1/1",
        ],
    )
    with GenotypePanel(f, genome_build="GRCh38") as p:
        assert identifiers(p.batches(1, positions=[21, 23])) == ["before", "after"]
        with pytest.raises(ValueError):
            list(p.batches(1, positions=[22]))


def test_invalid_selection_rejected_before_returning_rows(source, tmp_path):
    with GenotypePanel(source, genome_build="GRCh38") as p:
        for kwargs in (
            {"positions": [12]},
            {"chrom": 1, "positions": {"1": [12]}},
            {"positions": {"": [2]}},
            {"positions": {"1": 3}},
            {"chrom": 1, "positions": [12, 90], "end": 30},
            {"chrom": 1, "positions": "12"},
            *(
                {"chrom": 1, "positions": [12, last]}
                for last in (True, 1.1, 12.0, "12", 0, -1, 2**31)
            ),
        ):
            with pytest.raises(ValueError):
                next(p.batches(**kwargs, batch_size=1))
            with pytest.raises(ValueError):
                with p.arrays(workspace=tmp_path, **kwargs):
                    pytest.fail("Invalid selection published")
        assert identifiers(p.batches("1", 12, 90, positions=[90, 12])) == [
            "a",
            "b",
            "c",
        ]


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_shared_position_iterator_preserves_each_chromosome(tmp_path, order):
    f = indexed(
        tmp_path,
        "shared",
        [
            "1 12 a A T . PASS . GT 0/1",
            "1 15 b A G . PASS . GT 0/1",
            "2 12 c C G . PASS . GT 1/1",
            "2 15 d G T . PASS . GT 0/0",
        ],
    )

    def request():
        common = (n for n in (12, 12))
        return {"chr1": [15], **dict.fromkeys(order, common)}

    with GenotypePanel(f, genome_build="GRCh38") as panel:
        assert identifiers(panel.batches(positions=request())) == ["a", "b", "c"]
        with panel.arrays(positions=request(), workspace=tmp_path) as path:
            saved = json.loads((path / "manifest.json").read_text())
            assert saved["selection"]["positions"]["count"] == 3
            assert np.load(path / "dosage.npy").tolist() == [[1], [1], [2]]


def test_mapping_with_literal_contig_name_survives_both_scans(tmp_path):
    f = indexed(tmp_path, "named", ["chr. 100 a A T . PASS . GT 0/1"])
    with GenotypePanel(f, genome_build="GRCh38") as panel:
        sites = {"chr.": [100]}
        assert identifiers(panel.batches(positions=sites)) == ["a"]
        with panel.arrays(positions=sites, workspace=tmp_path) as path:
            assert np.load(path / "gt.npy").tolist() == [[[0, 1]]]


@pytest.mark.parametrize("csi", [True, False])
def test_ambiguous_index_coordinate_rejected_on_encounter(tmp_path, csi):
    f = indexed(
        tmp_path,
        "ambiguous",
        [
            "1 012 padded A T . PASS . GT 1/1",
            "1 12 plain A T . PASS . GT 0/1",
        ],
        csi=csi,
    )
    with GenotypePanel(f, genome_build="GRCh38") as panel:
        with pytest.raises(ValueError, match="leading zero"):
            list(panel.batches())
        with pytest.raises(ValueError, match="leading zero"):
            with panel.arrays("1", positions=[10, 12], workspace=tmp_path):
                pytest.fail("Ambiguous record exported")
        assert not list(tmp_path.glob("genomi-*"))
    with Callsets({"file": f}, genome_build="GRCh38") as reads:
        with pytest.raises(ValueError, match="leading zero"):
            reads.query(1, 10, 12)


def test_shared_iterable_with_distinct_cursors(tmp_path):
    class Sites:
        def __init__(self):
            self.table = iter([{"pos": 12}])

        def __iter__(self):
            return (row["pos"] for row in self.table)

    f = indexed(
        tmp_path,
        "wrapped",
        [
            "1 12 a A T . PASS . GT 0/1",
            "2 12 b C G . PASS . GT 1/1",
        ],
    )
    with GenotypePanel(f, genome_build="GRCh38") as panel:
        assert identifiers(panel.batches(positions=dict.fromkeys((2, 1), Sites()))) == [
            "a",
            "b",
        ]
        with panel.arrays(
            positions=dict.fromkeys((1, 2), Sites()), workspace=tmp_path
        ) as path:
            receipt = json.loads((path / "manifest.json").read_text())
            assert receipt["selection"]["positions"]["count"] == 2
            assert np.load(path / "dosage.npy").tolist() == [[1], [2]]


@pytest.mark.parametrize(
    ("chrom", "limit", "metadata", "reason"),
    [
        (
            "chrUn",
            20,
            "GRCh38\n##contig=<ID=chrUn,length=20>",
            "outside_declared_contig",
        ),
        ("chr1", 248956422, "GRCh38", "outside_assembly_contig"),
    ],
)
def test_indexed_calls_respect_source_bounds(tmp_path, chrom, limit, metadata, reason):
    f = indexed(
        tmp_path,
        "placed",
        [
            f"{chrom} {limit} valid A T . PASS . GT 0/1",
            f"{chrom} {limit + 20} invalid G C . PASS . GT 1/1",
        ],
        build=metadata,
    )
    with GenotypePanel(f, genome_build="GRCh38") as panel:
        assert identifiers(panel.batches(chrom, positions=[limit])) == ["valid"]
        with pytest.raises(ValueError, match=reason):
            list(panel.batches())
        with pytest.raises(ValueError, match=reason):
            with panel.arrays(chrom, positions=[limit + 20], workspace=tmp_path):
                pytest.fail("Invalid coordinate exported")
        assert not list(tmp_path.glob("genomi-*"))
    with Callsets({"file": f}, genome_build="GRCh38") as reads:
        assert reads.query(chrom, limit)["file"]["records"][0]["genotype"] == "0/1"
        with pytest.raises(ValueError, match=reason):
            reads.query(chrom, limit + 20)


def test_matching_primary_length_with_decimal_padding(tmp_path):
    f = indexed(
        tmp_path,
        "build",
        ["1 12 valid G A . PASS . GT 1/0"],
        build="unknown\n##contig=<ID=chr1,length=0249250621>",
    )
    with GenotypePanel(f, genome_build="GRCh37") as panel:
        assert panel.header_build == "GRCh37"
        assert identifiers(panel.batches()) == ["valid"]
    with pytest.raises(ValueError, match="build"):
        with GenotypePanel(f, genome_build="GRCh38"):
            pytest.fail("Contradictory build")
