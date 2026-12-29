from __future__ import annotations

import csv
import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from genomi.capabilities.ancestry import panel_build, reference_panels, source_context
from genomi.runtime.liftover import chain_file_path, get_liftover
from genomi.runtime.paths import ancestry_reference_panel_dir


# Three SNPs with curated GRCh38 -> GRCh37 coordinates. The panel-build tests
# use a deterministic lifter so CI exercises panel materialization without
# depending on host-installed UCSC chain files; runtime chain parsing is covered
# separately in test_liftover.py when the host has the liftover library.
_SYNTHETIC_GRCH38_MARKERS = [
    ("19:44908684:T:C", "19", 44908684, "T", "C", "0.10", "0.30"),
    ("19:44908822:C:T", "19", 44908822, "C", "T", "0.05", "0.22"),
    ("11:66560624:C:T", "11", 66560624, "C", "T", "0.42", "0.49"),
]
_EXPECTED_GRCH37_MARKER_IDS = [
    "19:45411941:T:C",
    "19:45412079:C:T",
    "11:66328095:C:T",
]


class _FakePanelLifter:
    _MAPPING = {
        ("19", 44908684): ("19", 45411941, "+"),
        ("19", 44908822): ("19", 45412079, "+"),
        ("11", 66560624): ("11", 66328095, "+"),
    }

    def lift_position_full(self, chrom: str, pos: int) -> tuple[str, int, str] | None:
        return self._MAPPING.get((chrom, pos))


def _write_synthetic_panel(
    panel_dir: Path,
    markers: list[tuple[str, str, int, str, str, str, str]] | None = None,
) -> None:
    if markers is None:
        markers = _SYNTHETIC_GRCH38_MARKERS
    panel_dir.mkdir(parents=True, exist_ok=True)
    with (panel_dir / "markers.tsv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(["marker_id", "chrom", "pos", "ref", "alt", "mean", "scale"])
        for row in markers:
            writer.writerow(row)
    with (panel_dir / "pca_loadings.tsv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(["marker_id", "PC1", "PC2"])
        for index, row in enumerate(markers):
            writer.writerow([row[0], f"0.{index + 1}", f"-0.{index + 1}"])
    (panel_dir / "samples.tsv").write_text(
        "sample_id\tpopulation\tsuperpopulation\tsex\nHG00096\tGBR\tEUR\tmale\n",
        encoding="utf-8",
    )
    (panel_dir / "reference_scores.tsv").write_text(
        "sample_id\tpopulation\tsuperpopulation\tPC1\tPC2\nHG00096\tGBR\tEUR\t-19.8\t-25.3\n",
        encoding="utf-8",
    )
    (panel_dir / "manifest.json").write_text(
        json.dumps(
            {
                "panel_id": source_context.PANEL_ID_GRCH38,
                "library": source_context.PANEL_LIBRARY_GRCH38,
                "genome_build": "GRCh38",
                "marker_count": len(markers),
                "sample_count": 1,
                "component_count": 2,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (panel_dir / "panel_stats.json").write_text(
        json.dumps({"marker_count": len(markers), "sample_count": 1}),
        encoding="utf-8",
    )


class PanelBuildRootTests(unittest.TestCase):
    def test_only_unique_forward_markers_and_their_loadings_survive(self) -> None:
        self.addCleanup(get_liftover.cache_clear)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_synthetic_panel(ancestry_reference_panel_dir(source_context.PANEL_ID_GRCH38, root=root))
            path = chain_file_path("38", "37", root=root)
            path.parent.mkdir(parents=True)
            # The second marker also has a lower-scored alignment to chrX.
            path.write_bytes(gzip.compress(
                b"chain 10 chr19 58617616 + 44908000 44909000 chr19 59128983 + 45411257 45412257 1\n1000\n\n"
                b"chain 5 chr19 58617616 + 44908821 44908822 chrX 155270560 + 1 2 2\n1\n\n"
                b"chain 10 chr11 135086622 + 66560623 66560624 chr11 135006516 - 1 2 3\n1\n\n"
            ))
            result = panel_build.build_grch37_panel_from_grch38(root=root)
            self.assertEqual(result["dropped_reasons"], {"unmapped": 1, "strand_flipped": 1})
            for file in ("markers", "pca_loadings"):
                rows = _read_tsv(Path(result["files"][file]))
                self.assertEqual([row["marker_id"] for row in rows], ["19:45411941:T:C"])

    def test_liftover_uses_the_same_library_root_as_the_panel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            grch38_dir = ancestry_reference_panel_dir(source_context.PANEL_ID_GRCH38, root=root)
            _write_synthetic_panel(grch38_dir)

            class FakeLifter:
                def lift_position_full(self, chrom: str, pos: int) -> tuple[str, int, str]:
                    return chrom, pos - 1, "+"

            with mock.patch.object(panel_build, "get_liftover", return_value=FakeLifter()) as get_liftover:
                result = panel_build.build_grch37_panel_from_grch38(root=root)

            self.assertEqual(result["status"], "completed")
            get_liftover.assert_called_once_with("GRCh38", "GRCh37", root=root)


class PanelBuildTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.grch38_dir = ancestry_reference_panel_dir(
            source_context.PANEL_ID_GRCH38, root=self.root
        )
        self.grch37_dir = ancestry_reference_panel_dir(
            source_context.PANEL_ID_GRCH37, root=self.root
        )
        _write_synthetic_panel(self.grch38_dir)
        self._liftover_patch = mock.patch.object(panel_build, "get_liftover", return_value=_FakePanelLifter())
        self._liftover_patch.start()

    def tearDown(self) -> None:
        self._liftover_patch.stop()
        self._tmp.cleanup()

    def test_build_lifts_markers_and_remaps_loadings(self) -> None:
        result = panel_build.build_grch37_panel_from_grch38(root=self.root)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["genome_build"], "GRCh37")
        self.assertEqual(result["source_panel_id"], source_context.PANEL_ID_GRCH38)
        self.assertEqual(result["marker_count"], 3)
        self.assertEqual(result["dropped_marker_count"], 0)

        lifted_markers = _read_tsv(self.grch37_dir / "markers.tsv")
        self.assertEqual(
            [row["marker_id"] for row in lifted_markers],
            _EXPECTED_GRCH37_MARKER_IDS,
        )
        self.assertEqual(
            [(row["chrom"], int(row["pos"])) for row in lifted_markers],
            [("19", 45411941), ("19", 45412079), ("11", 66328095)],
        )
        for row in lifted_markers:
            # Mean/scale must be preserved exactly.
            self.assertIn(row["mean"], {"0.10", "0.05", "0.42"})

        lifted_loadings = _read_tsv(self.grch37_dir / "pca_loadings.tsv")
        self.assertEqual(
            [row["marker_id"] for row in lifted_loadings],
            _EXPECTED_GRCH37_MARKER_IDS,
        )
        # Loadings rows must stay in lock step with markers.
        self.assertEqual(lifted_loadings[0]["PC1"], "0.1")
        self.assertEqual(lifted_loadings[2]["PC2"], "-0.3")

    def test_samples_and_scores_copied_verbatim(self) -> None:
        panel_build.build_grch37_panel_from_grch38(root=self.root)
        self.assertEqual(
            (self.grch37_dir / "samples.tsv").read_bytes(),
            (self.grch38_dir / "samples.tsv").read_bytes(),
        )
        self.assertEqual(
            (self.grch37_dir / "reference_scores.tsv").read_bytes(),
            (self.grch38_dir / "reference_scores.tsv").read_bytes(),
        )

    def test_all_sources_of_a_target_marker_collision_are_dropped(self) -> None:
        # The two C>T markers have different source IDs and loadings. The
        # T>C marker shares the target position but has its own marker ID.
        with mock.patch.object(
            _FakePanelLifter, "lift_position_full", return_value=("1", 11, "+")
        ):
            result = panel_build.build_grch37_panel_from_grch38(root=self.root)

        panel = reference_panels.load_panel("GRCh37", root=self.root)
        self.assertEqual(panel["marker_ids"], ["1:11:T:C"])
        self.assertEqual(panel["loadings"], [[0.1, -0.1]])
        self.assertEqual(
            _read_tsv(self.grch37_dir / "pca_loadings.tsv"),
            [{"marker_id": "1:11:T:C", "PC1": "0.1", "PC2": "-0.1"}],
        )
        for summary in (result, panel["manifest"], panel["stats"]):
            self.assertEqual(summary["marker_count"], 1)
            self.assertEqual(summary["dropped_marker_count"], 2)
            self.assertEqual(summary["dropped_reasons"], {"target_marker_collision": 2})

    def test_a_retained_marker_requires_a_loading_before_publishing_the_panel(self) -> None:
        path = self.grch38_dir / "pca_loadings.tsv"
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        path.write_text("".join(lines[:-1]), encoding="utf-8")
        with self.assertRaisesRegex(panel_build.PanelBuildError, "loadings missing marker IDs"):
            panel_build.build_grch37_panel_from_grch38(root=self.root)
        self.assertFalse(reference_panels.panel_installed("GRCh37", root=self.root))

    def test_derived_panel_cannot_hide_truncated_source_tables(self) -> None:
        for table in ("markers.tsv", "pca_loadings.tsv"):
            path = self.grch38_dir / table
            path.write_text("\n".join(path.read_text().splitlines()[:-1]) + "\n")
        with self.assertRaisesRegex(panel_build.PanelBuildError, "marker_count"):
            panel_build.build_grch37_panel_from_grch38(root=self.root)
        self.assertFalse(reference_panels.panel_installed("GRCh37", root=self.root))

    def test_duplicate_source_ids_rejected_before_writing_a_derivative(self) -> None:
        for table in ("markers.tsv", "pca_loadings.tsv"):
            with self.subTest(table=table):
                _write_synthetic_panel(self.grch38_dir)
                _duplicate_first_id(self.grch38_dir / table)
                with self.assertRaisesRegex(ValueError, "duplicate marker ID"):
                    reference_panels.load_panel("GRCh38", root=self.root)
                with self.assertRaisesRegex(panel_build.PanelBuildError, "duplicate marker ID"):
                    panel_build.build_grch37_panel_from_grch38(root=self.root)
                self.assertFalse(reference_panels.panel_installed("GRCh37", root=self.root))

    def test_collision_only_panel_preserves_headers_and_has_no_weights(self) -> None:
        _write_synthetic_panel(
            self.grch38_dir,
            [(f"1:{pos}:A:T", "1", pos, "A", "T", "0.5", "0.2") for pos in (1, 2, 3)],
        )
        with mock.patch.object(
            _FakePanelLifter, "lift_position_full", return_value=("1", 11, "+")
        ):
            result = panel_build.build_grch37_panel_from_grch38(root=self.root)

        self.assertEqual(result["dropped_reasons"], {"target_marker_collision": 3})
        panel = reference_panels.load_panel("GRCh37", root=self.root)
        self.assertEqual(panel["marker_ids"], [])
        self.assertEqual(panel["loadings"], [])
        for table in ("markers.tsv", "pca_loadings.tsv"):
            header = (self.grch38_dir / table).read_text().splitlines()[0]
            self.assertEqual((self.grch37_dir / table).read_text().splitlines(), [header])

    def test_duplicate_ids_in_cached_tables_require_a_rebuild(self) -> None:
        panel_build.build_grch37_panel_from_grch38(root=self.root)
        for table in ("markers.tsv", "pca_loadings.tsv"):
            with self.subTest(table=table):
                _duplicate_first_id(self.grch37_dir / table)
                with self.assertRaisesRegex(ValueError, "duplicate marker ID"):
                    reference_panels.load_panel("GRCh37", root=self.root)
                result = panel_build.build_grch37_panel_from_grch38(root=self.root)
                self.assertEqual(result["status"], "completed")
                panel = reference_panels.load_panel("GRCh37", root=self.root)
                self.assertEqual(panel["marker_ids"], _EXPECTED_GRCH37_MARKER_IDS)
                self.assertEqual(panel["loadings"], [[0.1, -0.1], [0.2, -0.2], [0.3, -0.3]])

    def test_manifest_records_provenance(self) -> None:
        panel_build.build_grch37_panel_from_grch38(root=self.root)
        manifest = json.loads((self.grch37_dir / "manifest.json").read_text())
        self.assertEqual(manifest["panel_id"], source_context.PANEL_ID_GRCH37)
        self.assertEqual(manifest["library"], source_context.PANEL_LIBRARY_GRCH37)
        self.assertEqual(manifest["genome_build"], "GRCh37")
        self.assertEqual(manifest["source_panel_id"], source_context.PANEL_ID_GRCH38)
        self.assertEqual(manifest["source_genome_build"], "GRCh38")
        self.assertEqual(manifest["marker_count"], 3)
        self.assertEqual(manifest["dropped_marker_count"], 0)
        self.assertIn("hg38ToHg19", manifest["lifted_with"])

    def test_missing_source_panel_raises(self) -> None:
        # Wipe the markers file so the build sees the source as incomplete.
        (self.grch38_dir / "markers.tsv").unlink()
        with self.assertRaises(panel_build.PanelBuildError):
            panel_build.build_grch37_panel_from_grch38(root=self.root)

    def test_valid_cache_preserves_weights_when_loading_rows_are_reordered(self) -> None:
        path = self.grch38_dir / "pca_loadings.tsv"
        header, *rows = path.read_text(encoding="utf-8").splitlines()
        path.write_text("\n".join([header, *reversed(rows)]) + "\n", encoding="utf-8")
        first = panel_build.build_grch37_panel_from_grch38(root=self.root)
        self.assertEqual(first["status"], "completed")
        second = panel_build.build_grch37_panel_from_grch38(root=self.root)
        self.assertEqual(second["status"], "cached")
        panel = reference_panels.load_panel("GRCh37", root=self.root)
        self.assertEqual(panel["marker_ids"], _EXPECTED_GRCH37_MARKER_IDS)
        self.assertEqual(panel["loadings"], [[0.1, -0.1], [0.2, -0.2], [0.3, -0.3]])

    def test_unmapped_marker_is_dropped(self) -> None:
        # Append a synthetic marker at an impossible coordinate so liftover
        # returns no match; it must be excluded from both files and counted.
        with (self.grch38_dir / "markers.tsv").open("a", encoding="utf-8") as handle:
            handle.write("1:99999999999:A:T\t1\t99999999999\tA\tT\t0.5\t0.5\n")
        with (self.grch38_dir / "pca_loadings.tsv").open("a", encoding="utf-8") as handle:
            handle.write("1:99999999999:A:T\t0.0\t0.0\n")
        for table in ("manifest.json", "panel_stats.json"):
            path = self.grch38_dir / table
            path.write_text(json.dumps({**json.loads(path.read_text()), "marker_count": 4}))
        result = panel_build.build_grch37_panel_from_grch38(root=self.root, force=True)
        self.assertEqual(result["marker_count"], 3)
        self.assertEqual(result["dropped_marker_count"], 1)
        self.assertEqual(result["dropped_reasons"], {"unmapped": 1})
        markers = _read_tsv(self.grch37_dir / "markers.tsv")
        self.assertEqual(len(markers), 3)
        loadings = _read_tsv(self.grch37_dir / "pca_loadings.tsv")
        self.assertEqual(len(loadings), 3)

    def test_non_autosomal_lift_is_counted_as_a_dropped_marker(self) -> None:
        mapping = dict(_FakePanelLifter._MAPPING)
        mapping[("19", 44908684)] = ("X", 1234, "+")
        with mock.patch.object(_FakePanelLifter, "_MAPPING", mapping):
            result = panel_build.build_grch37_panel_from_grch38(root=self.root)
        self.assertEqual(result["marker_count"], 2)
        self.assertEqual(result["dropped_reasons"], {"non_autosomal": 1})
        self.assertEqual(reference_panels.load_panel("GRCh37", self.root)["marker_ids"], _EXPECTED_GRCH37_MARKER_IDS[1:])

    def test_cached_panel_with_extra_loading_or_mismatched_count_is_rebuilt(self) -> None:
        panel_build.build_grch37_panel_from_grch38(root=self.root)
        with (self.grch37_dir / "pca_loadings.tsv").open("a") as handle:
            handle.write("extra\t1\t0\n")
        self.assertEqual(panel_build.build_grch37_panel_from_grch38(root=self.root)["status"], "completed")
        path = self.grch37_dir / "manifest.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "marker_count": 1}))
        self.assertEqual(panel_build.build_grch37_panel_from_grch38(root=self.root)["status"], "completed")
        self.assertEqual(panel_build.build_grch37_panel_from_grch38(root=self.root)["status"], "cached")


def _duplicate_first_id(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    first_id = lines[1].split("\t", 1)[0]
    lines.append(first_id + "\t" + lines[2].split("\t", 1)[1])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _read_tsv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle, delimiter="\t")]


if __name__ == "__main__":
    unittest.main()
