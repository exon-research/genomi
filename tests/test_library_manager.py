from __future__ import annotations

import gzip
import io
import json
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from genomi.capabilities.ancestry import reference_panels
from genomi.runtime.libraries import manager, registry
from tests.support.capabilities.ancestry_panel import write_synthetic_panel


def _seed(root: Path, library_id: str) -> None:
    """Create empty files at every required path of a library so status() reports
    it installed under a temp GENOMI_HOME."""
    for rel in registry.get(library_id).required_paths:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("seed", encoding="utf-8")


class StatusAndInventoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_status_missing_offline(self) -> None:
        status = manager.status("clinvar-grch38", root=self.root)
        self.assertFalse(status["installed"])
        self.assertEqual(status["status"], "not_installed")
        self.assertIn("--libraries clinvar-grch38", status["install_command"])
        self.assertEqual(status["install_libraries"], ["clinvar-grch38"])

    def test_status_installed_offline(self) -> None:
        _seed(self.root, "gencc")
        status = manager.status("gencc", root=self.root)
        self.assertTrue(status["installed"])
        self.assertEqual(status["status"], "installed")
        self.assertEqual(status["missing_paths"], [])

    def test_status_online(self) -> None:
        status = manager.status("gnomad", root=self.root)
        self.assertEqual(status["status"], "online")
        self.assertTrue(status["installed"])
        self.assertEqual(status["kind"], "online")
        self.assertEqual(status["required_paths"], [])

    def test_status_parameterized_template_is_not_installed(self) -> None:
        status = manager.status("prs-scoring-file", root=self.root)
        self.assertEqual(status["status"], "parameterized_template")
        self.assertFalse(status["installed"])
        self.assertEqual(status["install_libraries"], [])

    def test_prs_scoring_file_status_is_parameterized(self) -> None:
        status = manager.prs_scoring_file_status(
            score_id="PGS900001",
            genome_build="GRCh38",
            root=self.root,
            validation={"reason": "missing_or_invalid_manifest"},
        )

        self.assertEqual(status["library"], "PGS900001")
        self.assertEqual(status["template_library"], "prs-scoring-file")
        self.assertEqual(status["kind"], "parameterized")
        self.assertFalse(status["installed"])
        self.assertEqual(status["status"], "not_installed")
        self.assertEqual(status["validation"]["reason"], "missing_or_invalid_manifest")
        self.assertIn("prs.import_scoring_file", status["install_command"])

    def test_installed_version_reads_the_release_the_library_file_states(self) -> None:
        target = self.root / registry.get("clinvar-grch38").targets[0]
        target.parent.mkdir(parents=True)
        with gzip.open(target, "wt", encoding="utf-8") as handle:
            handle.write("##fileformat=VCFv4.2\n##fileDate=2026-02-02\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n")
        manager._manifest_path(target).write_text(
            json.dumps({"downloaded_at_utc": "2026-02-03T08:00:00+00:00", "last_modified": "Mon, 02 Feb 2026 20:00:00 GMT"}),
            encoding="utf-8",
        )

        self.assertEqual(
            manager.installed_version("clinvar-grch38", root=self.root),
            {
                "library": "clinvar-grch38",
                "release": "2026-02-02",
                "retrieved_at_utc": "2026-02-03T08:00:00+00:00",
                "source_last_modified": "Mon, 02 Feb 2026 20:00:00 GMT",
            },
        )

    def test_installed_version_of_a_library_that_is_not_installed_names_only_the_library(self) -> None:
        self.assertEqual(manager.installed_version("clinvar-grch37", root=self.root), {"library": "clinvar-grch37"})

    def test_prs_scoring_file_publish_reuses_valid_existing_cache(self) -> None:
        target = self.root / "prs" / "PGS900001" / "GRCh38"
        staging = self.root / "prs" / ".import-test"
        target.mkdir(parents=True)
        staging.mkdir(parents=True)
        (target / "manifest.json").write_text("old\n", encoding="utf-8")
        (staging / "manifest.json").write_text("new\n", encoding="utf-8")

        result = manager.publish_prs_scoring_file_cache(
            staging,
            target,
            force=False,
            existing_cache_valid=lambda path: path == target,
        )

        self.assertEqual(result, "already_exists")
        self.assertEqual((target / "manifest.json").read_text(encoding="utf-8"), "old\n")
        self.assertTrue(staging.exists())

    def test_msigdb_install_command_has_gmt_hint(self) -> None:
        self.assertIn("--msigdb-gmt", manager.status("msigdb-hallmark", root=self.root)["install_command"])

    def test_linux_only_binary_status_is_not_applicable_off_linux(self) -> None:
        with mock.patch("genomi.runtime.libraries.manager.sys.platform", "darwin"), \
             mock.patch("genomi.runtime.libraries.manager.platform.machine", return_value="arm64"):
            status = manager.status("minimap2-binary", root=self.root)

        self.assertEqual(status["status"], "not_applicable")
        self.assertFalse(status["installed"])
        self.assertIn("linux x86_64 only", status["reason"])

    def test_inventory_counts(self) -> None:
        inv = manager.inventory(root=self.root)
        expected_count = sum(1 for spec in registry.all_specs() if spec.kind.value != "parameterized")
        self.assertEqual(inv["summary"]["library_count"], expected_count)
        self.assertEqual(
            inv["summary"]["installed_count"],
            sum(1 for item in inv["libraries"] if item["installed"]),
        )
        self.assertEqual(
            inv["summary"]["missing_count"],
            sum(1 for item in inv["libraries"] if item["status"] == "not_installed"),
        )
        self.assertEqual(
            inv["summary"]["manual_source_required_count"],
            sum(1 for item in inv["libraries"] if item["status"] == "manual_source_required"),
        )
        self.assertEqual(
            inv["summary"]["not_applicable_count"],
            sum(1 for item in inv["libraries"] if item["status"] == "not_applicable"),
        )
        ids = {item["library"] for item in inv["libraries"]}
        self.assertIn("gnomad", ids)

    def test_install_command_and_resolve_selection(self) -> None:
        self.assertEqual(manager.install_command(["hpo", "gencc"]), "genomi install --libraries hpo,gencc")
        self.assertEqual(
            manager.resolve_selection("common-questions"),
            ["clinvar-grch38", "hpo", "gencc", "pgs-catalog-score-metadata"],
        )
        self.assertEqual(len(manager.resolve_selection("everything")), 19)
        self.assertIn("everything", manager.purposes())


class EnsureTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_ensure_missing_returns_install_request(self) -> None:
        result = manager.ensure(
            "clinvar-grch38", intent="match", operation="clinvar.match_variants", root=self.root
        )
        self.assertEqual(result["status"], "requires_library_install")
        self.assertFalse(result["tool_will_work"])
        self.assertEqual(result["missing_library"]["library"], "clinvar-grch38")
        self.assertIn("--libraries clinvar-grch38", result["missing_library"]["install_command"])
        self.assertIn("install_command", result["ask_user"])

    def test_ensure_present_returns_available_without_network(self) -> None:
        _seed(self.root, "gencc")
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("no network on hot path")):
            result = manager.ensure("gencc", root=self.root)
        self.assertEqual(result["status"], "available")
        self.assertTrue(result["installed"])

    def test_ensure_online_reachable(self) -> None:
        with mock.patch("urllib.request.urlopen", return_value=mock.MagicMock()):
            result = manager.ensure("gnomad", root=self.root)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["kind"], "online")

    def test_ensure_online_unreachable_is_source_unavailable(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            result = manager.ensure("pgs-catalog", root=self.root)
        self.assertEqual(result["status"], "source_unavailable")
        self.assertFalse(result["source_status"]["reachable"])

    def test_ensure_parameterized_template_is_not_available(self) -> None:
        result = manager.ensure("prs-scoring-file", root=self.root)
        self.assertEqual(result["status"], "parameterized_template")
        self.assertFalse(result["installed"])

    def test_ensure_linux_only_binary_is_not_applicable_off_linux(self) -> None:
        with mock.patch("genomi.runtime.libraries.manager.sys.platform", "darwin"), \
             mock.patch("genomi.runtime.libraries.manager.platform.machine", return_value="arm64"):
            result = manager.ensure("minimap2-binary", root=self.root)

        self.assertEqual(result["status"], "not_applicable")
        self.assertFalse(result["tool_will_work"])
        self.assertIn("linux x86_64 only", result["reason"])


def _write_panel(path: Path) -> None:
    write_synthetic_panel(
        path, samples=[{"sample_id": "S1"}, {"sample_id": "S2"}],
        markers=[{"chrom": "1", "pos": 101, "ref": "A", "alt": "C"}],
        genotype_rows=[[0, 2]], component_count=1,
    )


class AncestryInstallTests(unittest.TestCase):
    library = "ancestry-1000g-30x-grch38"

    def setUp(self) -> None:
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        self.source = self.root / "source"
        _write_panel(self.source)
        self.paths = reference_panels.panel_paths(root=self.root)

    def install_panel(self) -> str:
        result, = manager.install(self.library, root=self.root, ancestry_panel_dir=self.source)
        return result["status"]

    def test_retry_repairs_manifest_only_install(self) -> None:
        self.paths["panel_dir"].mkdir(parents=True)
        self.paths["manifest"].write_text("{}")
        self.assertEqual(manager.status(self.library, root=self.root)["status"], "not_installed")
        self.assertEqual(self.install_panel(), "completed")
        self.assertEqual(manager.ensure(self.library, root=self.root)["status"], "available")
        self.assertEqual(reference_panels.load_panel(root=self.root)["marker_ids"], ["1:101:A:C"])
        self.assertEqual(self.install_panel(), "cached")

    def test_retry_repairs_inconsistent_tables(self) -> None:
        self.install_panel()
        self.paths["reference_scores"].write_text("sample_id\tPC1\nS1\t1.0\n")
        blocked = manager.ensure(self.library, root=self.root)
        self.assertEqual(blocked["status"], "requires_library_install")
        self.assertEqual(blocked["missing_library"]["status"], "invalid_install")
        self.assertEqual(self.install_panel(), "completed")
        self.assertEqual(manager.ensure(self.library, root=self.root)["status"], "available")
        samples = reference_panels.load_panel(root=self.root)["samples"]
        self.assertEqual([row["sample_id"] for row in samples], ["S1", "S2"])

    def test_archive_repair_preserves_unrelated_files(self) -> None:
        self.paths["panel_dir"].mkdir(parents=True)
        notes = self.paths["panel_dir"] / "notes.txt"
        notes.write_text("local notes")
        archive = self.root / "panel.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(self.source, arcname="panel")
        result = manager.refresh(self.library, root=self.root, ancestry_panel_url=archive.as_uri())
        self.assertEqual(result["status"], "completed")
        self.assertEqual(reference_panels.load_panel(root=self.root)["marker_ids"], ["1:101:A:C"])
        self.assertEqual(notes.read_text(), "local notes")

    def test_incomplete_archive_leaves_installed_panel_intact(self) -> None:
        self.install_panel()
        original = reference_panels.load_panel(root=self.root)
        archive = self.root / "partial.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(self.paths["panel_stats"], arcname="panel/manifest.json")
        with self.assertRaises(FileNotFoundError):
            manager.refresh(self.library, root=self.root, force=True, ancestry_panel_url=archive.as_uri())
        self.assertEqual(reference_panels.load_panel(root=self.root), original)


class RefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_refresh_online_is_a_noop(self) -> None:
        self.assertEqual(manager.refresh("gnomad", root=self.root)["status"], "skipped")

    def test_refresh_http_single_file_passes_through(self) -> None:
        with mock.patch.object(
            manager.source_fetch,
            "refresh_or_download",
            return_value={"status": "downloaded", "output": "x"},
        ) as fetch:
            result = manager.refresh("clinvar-grch38", root=self.root)
        fetch.assert_called_once()
        self.assertEqual(result["status"], "downloaded")
        self.assertEqual(result["library"], "clinvar-grch38")

    def test_refresh_http_multi_file_aggregates(self) -> None:
        # HPO has two source files; the aggregate status is the strongest one.
        with mock.patch.object(
            manager.source_fetch,
            "refresh_or_download",
            side_effect=[{"status": "up_to_date"}, {"status": "downloaded"}],
        ) as fetch:
            result = manager.refresh("hpo", root=self.root)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(result["status"], "downloaded")
        self.assertEqual(result["library"], "hpo")

    def test_missing_request_names_the_library_and_its_install_command(self) -> None:
        request = manager.missing_request("hpo", intent="phenotype gene lookup", operation="phenotype.x", root=self.root)

        self.assertEqual(request["status"], "requires_library_install")
        self.assertEqual(
            sorted(request["missing_library"]),
            [
                "helps",
                "install_command",
                "install_libraries",
                "installed",
                "kind",
                "library",
                "manual_source_required",
                "size_class",
                "status",
                "title",
            ],
        )
        self.assertEqual(request["ask_user"]["install_command"], request["missing_library"]["install_command"])

    def test_refresh_manual_without_source_reports_required(self) -> None:
        result = manager.refresh("msigdb-hallmark", root=self.root)
        self.assertEqual(result["status"], "manual_source_required")
        self.assertIn("--msigdb-gmt", result["install_command"])

    def test_refresh_parameterized_template_points_to_capability_operation(self) -> None:
        result = manager.refresh("prs-scoring-file", root=self.root)
        self.assertEqual(result["status"], "parameterized_template")
        self.assertIn("prs.import_scoring_file", result["reason"])

    def test_refresh_manual_with_source_path_copies(self) -> None:
        source = self.root / "h.all.symbols.gmt"
        source.write_text("HALLMARK_X\tdesc\tGENE1\tGENE2\n", encoding="utf-8")
        result = manager.refresh("msigdb-hallmark", root=self.root, msigdb_gmt=str(source))
        self.assertEqual(result["status"], "completed")
        installed = self.root / registry.get("msigdb-hallmark").required_paths[0]
        self.assertTrue(installed.is_file())
        self.assertIn("HALLMARK_X", installed.read_text())

    def test_refresh_pinned_binary_skipped_off_linux(self) -> None:
        with mock.patch("genomi.runtime.libraries.manager.sys.platform", "darwin"):
            result = manager.refresh("minimap2-binary", root=self.root)
        self.assertEqual(result["status"], "not_applicable")

    def test_cellmarker_download_and_normalized_rows_use_the_same_release(self) -> None:
        from openpyxl import Workbook

        book = Workbook()
        book.active.append(["cell_name", "Symbol"])
        book.active.append(["T cell", "CD3D"])
        data = io.BytesIO()
        book.save(data)
        data.seek(0)
        data.headers = {"ETag": "markers"}
        with mock.patch("urllib.request.urlopen", return_value=data) as request:
            result = manager.refresh("cellmarker-human", root=self.root)
        home = "https://bio-bigdata.hrbmu.edu.cn/CellMarker2.0/"
        self.assertEqual(request.call_args.args[0].full_url, home + "CellMarker_download_files/file/Cell_marker_Human.xlsx")
        row = Path(result["output"]).read_text().splitlines()[1].split("\t")
        self.assertEqual((row[0], row[1], row[-1]), ("T cell", "CD3D", home))

    def test_refresh_xlsx_uses_cached_output_when_freshness_source_unavailable(self) -> None:
        spec = registry.get("cellmarker-human")
        output = self.root / spec.targets[0]
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("normalized\n", encoding="utf-8")
        xlsx = output.with_suffix(".source.xlsx")
        xlsx.write_bytes(b"source")
        xlsx.with_name(xlsx.name + ".genomi-manifest.json").write_text(
            json.dumps(
                {
                    "library": "cellmarker-human-source",
                    "source_url": spec.source.urls[0],
                    "output": str(xlsx),
                    "etag": "previous",
                }
            ),
            encoding="utf-8",
        )

        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timed out")):
            result = manager.refresh("cellmarker-human", root=self.root)

        self.assertEqual(result["status"], "cached")
        self.assertEqual(result["freshness"], "freshness_check_unavailable")
        self.assertFalse(result["source_status"]["reachable"])
        self.assertEqual(result["output"], str(output))

    def test_refresh_derived_ancestry_panel_passes_root_to_builder(self) -> None:
        _write_panel(reference_panels.panel_dir(root=self.root))
        _seed(self.root, "liftover-chains")
        with mock.patch(
            "genomi.capabilities.ancestry.panel_build.build_grch37_panel_from_grch38",
            return_value={"status": "completed", "panel_id": "1000g_30x_grch37"},
        ) as build:
            result = manager.refresh("ancestry-1000g-30x-grch37", force=True, root=self.root)
        build.assert_called_once_with(force=True, root=self.root)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["library"], "ancestry-1000g-30x-grch37")


if __name__ == "__main__":
    unittest.main()
