"""Check pandas interoperability on both file-backed and retained site joins."""

from pathlib import Path

import pytest

from genomi import Callsets, GenomeTables
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_callsets import indexed
from tests.test_multi_intake import vcf

pd = pytest.importorskip("pandas")

RECORD = "chr1 104 . C T,G . PASS . GT:AD 0|2:13,0,17"


class TestSiteFrames(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def test_mapped_columns_and_nullable_sites_match_between_readers(self):
        root = self.genomi_home
        root.mkdir(parents=True, exist_ok=True)
        source = vcf(root / "original.vcf", RECORD)["path"]
        self.tool(
            "genomi.parse_source",
            source=source,
            genome_build="GRCh38",
            auto_reference_fasta=False,
        )
        Path(source).unlink()
        bgzf = indexed(root, "input", [RECORD])
        frame = pd.DataFrame(
            {
                "contig": pd.array([1, 1, 1, 1, None], dtype="Int64"),
                "at": [104, None, 104, 100, 104],
                "last": pd.array([105, 110, 104, None, 104], dtype="Int64"),
                "ref": ["C"] * 5,
                "alt": ["G"] * 5,
                "label": ["first", pd.NA, "second", "third", "fourth"],
                "weight": [1.0, 3.5, 2.0, 1.0, 2.0],
            },
            index=[7, 4, 7, 5, 2],
        )
        original = frame.copy(deep=True)
        columns = dict(chrom="contig", pos="at", end="last", ref="ref", alt="alt")
        with (
            GenomeTables(workspace=root) as genome,
            Callsets({"S": bgzf}, genome_build="GRCh38") as panel,
        ):
            stored = list(
                genome.join_sites(frame, genome_build="GRCh38", columns=columns)
            )
            direct = list(panel.join_sites(frame, columns=columns))
            for rows in (stored, direct):
                assert [r["site_number"] for r in rows] == [1, 2, 3, 4, 5]
                assert [r["site"]["label"] for r in rows] == [
                    "first",
                    "",
                    "second",
                    "third",
                    "fourth",
                ]
                assert rows[0]["site"] == dict(
                    contig="1",
                    at="104",
                    last="105",
                    ref="C",
                    alt="G",
                    label="first",
                    weight="1.0",
                )
            assert [r["site"] for r in direct] == [r["site"] for r in stored]
            for groups in (stored, [r["samples"]["S"] for r in direct]):
                assert [g.get("reason") for g in groups] == [
                    None,
                    "missing_coordinates",
                    None,
                    "missing_coordinates",
                    "missing_coordinates",
                ]
                for i in (0, 2):
                    (record,) = groups[i]["records"]
                    (link,) = record["allele_links"]
                    assert (link["sample_alt_index"], link["copies"]) == (2, 1)
            leading = pd.DataFrame(
                {
                    "#label": ["alias", "literal"],
                    "chrom": ["1", "chrchr1"],
                    "pos": pd.Series([104, 104], dtype=pd.SparseDtype("float64", 0)),
                }
            )
            retained = list(genome.join_sites(leading, genome_build="GRCh38"))
            raw = list(panel.join_sites(leading))
            assert [r["site"] for r in raw] == [r["site"] for r in retained]
            for groups in [retained, [r["samples"]["S"] for r in raw]]:
                assert [len(g["records"]) for g in groups] == [1, 0]
            incomplete = frame.iloc[:1].assign(ref=pd.NA)
            (a,) = genome.join_sites(incomplete, genome_build="GRCh38", columns=columns)
            (b,) = panel.join_sites(incomplete, columns=columns)
            for group in [a, b["samples"]["S"]]:
                (record,) = group["records"]
                assert record["allele_links"] == []
        pd.testing.assert_frame_equal(original, frame)


def test_table_order_and_missing_coordinates_round_trip(tmp_path):
    frame = pd.DataFrame(
        {
            "chrom": [1.0, 2, 1],
            "pos": pd.array([104, 120, None], dtype="Int64"),
            "term": ["α", "β", "γ"],
        }
    )
    sites = [
        {"chrom": "1", "pos": 104, "term": "α"},
        {"chrom": "2", "pos": 120, "term": "β"},
        {"chrom": "1", "pos": None, "term": "γ"},
    ]
    with Callsets(
        {"S": indexed(tmp_path, "input", [RECORD])}, genome_build="GRCh38"
    ) as panel:
        assert list(panel.join_sites(frame)) == list(panel.join_sites(sites))
        assert list(panel.join_sites(frame.iloc[:0])) == []
        (hit,) = panel.join_sites(frame, overlaps_only=True)
        assert hit["site"]["term"] == "α"


def test_no_lossy_coordinates_or_silent_column_selection(tmp_path):
    frames = [
        pd.DataFrame([[1, 104, 101]], columns=["chrom", "pos", "pos"]),
        pd.DataFrame([[1, 104, "X"]], columns=["chrom", "pos", 0]),
        pd.DataFrame({"chrom": [1], "pos": [104.5]}),
        pd.DataFrame({"chrom": [1], "pos": [float("inf")]}),
        pd.DataFrame({"chrom": [1], "pos": pd.array([16777217], dtype="float32")}),
        pd.DataFrame(
            {
                "chrom": [1],
                "pos": pd.Series([16777217], dtype="float32").astype("category"),
            }
        ),
        pd.DataFrame(
            {
                "chrom": [1],
                "pos": [104],
                "end": pd.Series([16777217], dtype=pd.SparseDtype("float32", 0)),
            }
        ),
        pd.DataFrame({"chrom": [1], "pos": [104], "notes": [["A", "B"]]}),
        pd.DataFrame({"chrom": [1], "pos": [104], "genome_build": ["GRCh37"]}),
    ]
    with Callsets(
        {"S": indexed(tmp_path, "input", [RECORD])}, genome_build="GRCh38"
    ) as panel:
        for frame in frames:
            with pytest.raises(ValueError):
                list(panel.join_sites(frame))
