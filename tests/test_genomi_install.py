from __future__ import annotations

from pathlib import Path
import unittest
from unittest import mock

from genomi.interfaces.cli import build_parser
from genomi.operations import call_operation
from tests.support.active_genome_index.migration_fixtures import registered_snapshot

from tests.support.runtime.genomi import GenomiRuntimeTestCase


class GenomiInstallTests(GenomiRuntimeTestCase):
    def test_bare_install_defaults_to_everything(self) -> None:
        # `genomi install` with no flags updates everything: libraries default
        # to 'everything'; runtime update and approved AGI migration are unconditional in
        # the operation, not flags.
        args = build_parser().parse_args(["install"])
        self.assertEqual(args.libraries, "everything")
        self.assertFalse(args.force)

    def test_cli_install_requests_everything(self) -> None:
        # The command front door forwards the library selection; runtime update,
        # reindex, and approved AGI migration are unconditional in the operation, so the
        # CLI forwards only the current install parameters.
        captured: dict[str, object] = {}

        def _capture(operation: str, params: dict[str, object]) -> dict[str, object]:
            captured["operation"] = operation
            captured["params"] = params
            return {"status": "completed"}

        args = build_parser().parse_args(["install"])
        with mock.patch("genomi.interfaces.cli.call_operation", _capture):
            args.func(args)

        self.assertEqual(captured["operation"], "genomi.install")
        self.assertEqual(captured["params"], {"libraries": "everything", "force": False})

    def test_install_tool_accepts_bare_call(self) -> None:
        from genomi.operations.registry.table import OPERATIONS

        by_name = {op.name: op for op in OPERATIONS}
        description = by_name["genomi.install"].tool_definition()["description"]
        self.assertIn("install", description.lower())
        self.assertEqual(by_name["genomi.install"].tool_definition()["inputSchema"].get("required", []), [])

    def test_install_persists_response_profile_without_context_disclosure(self) -> None:
        with mock.patch("genomi.operations.registry.handlers_admin._refresh_public_retrieval_indexes",
                        return_value=([{"status": "completed"}], [])):
            result = call_operation("genomi.install", {"response_profile": "expert"})

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["install"]["status"], "completed")
        self.assertEqual(result["active_response_profile"]["id"], "expert")
        self.assertEqual(result["install_scope"]["updates"][0], "genomi_home_setup")
        # The operation always attempts the runtime pull; here the runtime is
        # not a git checkout (base test default), so it reports "unmanaged".
        self.assertEqual(result["runtime_update"]["status"], "unmanaged")

    def test_overall_status_tracks_required_steps_independently(self) -> None:
        from genomi.operations.registry import handlers_admin as admin

        refreshed = ([{"status": "completed"}], [])
        unavailable = [{"status": "source_unavailable"}]
        complete = {"status": "completed"}
        for runtime, links, indexes, expected in [
            (complete, complete, refreshed, "completed"),
            ({"status": "unmanaged"}, {"status": "skipped", "reason": "skill_assets_unavailable"}, refreshed, "completed"),
            ({"status": "skipped", "reason": "disabled"}, complete, refreshed, "completed"),
            ({"status": "skipped", "reason": "uncommitted_changes"}, complete, refreshed, "partial"),
            ({**complete, "dependency_sync": {"status": "skipped"}}, complete, refreshed, "completed"),
            ({**complete, "dependency_sync": {"status": "action_required"}}, complete, refreshed, "partial"),
            (complete, {"status": "partial"}, refreshed, "partial"),
            (complete, complete, ([], unavailable), "partial"),
            (complete, complete, (refreshed[0], unavailable), "partial"),
            (complete, complete, ([], []), "partial"),
            (complete, complete, ([{"source": "pgs_scores", "status": "failed"}], []), "partial"),
        ]:
            with (
                self.subTest(runtime=runtime, links=links, indexes=indexes),
                mock.patch.object(admin, "_runtime_update_step", return_value=runtime),
                mock.patch.object(admin, "_reconcile_host_skill_links_step", return_value=links),
                mock.patch.object(admin, "_refresh_public_retrieval_indexes", return_value=indexes),
            ):
                result = call_operation("genomi.install", {"libraries": "gnomad"})
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["install"]["status"], "completed")
                failures = [row for row in indexes[0] if row["status"] != "completed"]
                self.assertEqual(result["reindex"]["errors"], indexes[1] + failures)

    def test_only_absent_unrequested_score_metadata_can_skip_reindexing(self) -> None:
        unrelated = call_operation("genomi.install", {"libraries": "gnomad"})
        self.assertEqual(unrelated["status"], "completed")
        self.assertEqual(unrelated["reindex"]["status"], "skipped")
        self.assertEqual(unrelated["reindex"]["reason"], "optional_library_not_selected")
        self.assertEqual(unrelated["reindex"]["errors"], [])

        requested = call_operation("genomi.install", {"libraries": "pgs-catalog-score-metadata"})
        self.assertEqual(requested["status"], "partial")
        self.assertEqual(requested["reindex"]["status"], "not_refreshed")
        repair = requested["reindex"]["errors"][0]["ask_user"]["install_command"]
        self.assertIn("pgs-catalog-score-metadata", repair)

    def test_an_installed_index_with_a_write_failure_stays_partial(self) -> None:
        import sqlite3

        with mock.patch("genomi.capabilities.prs.pgs_catalog.refresh_score_search_index",
                        side_effect=sqlite3.OperationalError("index could not be written")):
            result = call_operation("genomi.install", {"libraries": "gnomad"})
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reindex"]["status"], "not_refreshed")
        self.assertEqual(result["reindex"]["errors"][0]["source"], "pgs_scores")

    def test_command_reports_partial_install_to_the_calling_shell(self) -> None:
        import io
        import json

        from genomi.interfaces.cli import main

        with (
            mock.patch("genomi.operations.registry.handlers_admin._refresh_public_retrieval_indexes",
                       return_value=([], [{"status": "source_unavailable"}])),
            mock.patch("sys.stdout", new_callable=io.StringIO) as stdout,
        ):
            code = main(["install", "--libraries", "gnomad"])
        self.assertEqual(code, 1)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["status"], "partial")
        self.assertEqual(payload["reindex"]["status"], "not_refreshed")

    def test_library_inventory_points_to_genomi_install_command(self) -> None:
        result = call_operation("genomi.install", {})
        commands = [item["install_command"] for item in result["library_inventory"]["libraries"]]

        self.assertTrue(commands)
        self.assertTrue(all(command.startswith("genomi install --libraries ") for command in commands))

    def test_install_seals_a_journal_written_by_an_earlier_genomi(self) -> None:
        from genomi.capabilities.journal import journal
        from genomi.capabilities.journal.journal import _sealing, _store
        from genomi.runtime import store_keys

        call_operation("journal.append_entry", {"scope": "project", "entry_type": "observation", "content": "A note."})
        path = journal.journal_db_path("project")
        with _store._connect(path) as connection:
            path.write_bytes(connection.serialize())
        # As this computer was before its earlier journals were listed.
        store_keys.forget_key(_sealing.list_key_id())
        (self.genomi_home / "journals" / "earlier-journals.sealed").unlink()
        self.assertEqual(call_operation("genomi.install", {})["journal_sealing"], {
            "status": "completed", "sealed_journal_count": 1, "not_sealed_journal_count": 0, "waiting_for_folder_count": 0,
        })
        self.assertTrue(path.read_bytes().startswith(b"GENOMI-SEALED-SQLITE"))
        found = call_operation("journal.search_entries", {"scope": "project"})["entries"]
        self.assertEqual([entry["content"] for entry in found], ["A note."])

    def test_install_schedules_only_a_pinned_agi_even_after_source_removal(self) -> None:
        run = registered_snapshot(self.genomi_home)
        with mock.patch("genomi.runtime.background_jobs.start_operation_job", return_value={
            "job_id": "job-x", "reused_existing": True,
        }) as start:
            result = call_operation("genomi.install", {})
        start.assert_called_once_with("active_genome_index.migrate", {"agi_snapshot_id": run["agi_snapshot_id"]})
        plan = result["agi_migration"]
        self.assertEqual((plan["checked"], plan["stale"]), (1, 1))
        entry = plan["launched"][0]
        self.assertEqual(entry["stored_agi_schema_version"], 11)
        self.assertEqual(entry["check"], {"operation": "genomi.check_background_job", "params": {"job_id": "job-x"}})
        self.assertTrue(entry["reused_existing"])
        self.assertEqual(result["runtime_update"]["status"], "unmanaged")

    def test_install_leaves_unapproved_agis_private(self) -> None:
        registered_snapshot(self.genomi_home, grant=False)
        with mock.patch("genomi.runtime.context.agi_migration.agi_migration_needed") as inspect:
            plan = call_operation("genomi.install", {})["agi_migration"]
        inspect.assert_not_called()
        self.assertEqual(plan["scope"], "session_approved")
        self.assertEqual((plan["checked"], plan["launched"], plan["skipped"]), (0, [], []))

    def test_unsupported_agi_explains_what_requires_reimport(self) -> None:
        registered_snapshot(self.genomi_home, version=8)
        with mock.patch("genomi.runtime.background_jobs.start_operation_job") as start:
            result = call_operation("genomi.install", {})
        start.assert_not_called()
        self.assertEqual(result["status"], "partial")
        blocked = result["agi_migration"]["skipped"][0]
        self.assertEqual(blocked["reason"], "unverified_reference_confidence")
        self.assertEqual(blocked["next_actions"], [
            {"operation": "genomi.parse_source", "action": "request_original_reimport"}
        ])

    def test_skip_env_suppresses_runtime_git_pull(self) -> None:
        # The gate's whole reason for existing: a non-git distribution sets it so
        # packaged installs can suppress runtime git pull.
        with mock.patch.dict("os.environ", {"GENOMI_SKIP_RUNTIME_GIT_PULL": "1"}):
            result = call_operation(
                "genomi.install", {}
            )
        runtime_update = result["runtime_update"]
        self.assertEqual(runtime_update["status"], "skipped")
        self.assertFalse(runtime_update["restart_required"])
        self.assertIn("GENOMI_SKIP_RUNTIME_GIT_PULL", runtime_update["message"])


class InstallLibraryStepTests(unittest.TestCase):
    def test_unavailable_and_incomplete_multifile_libraries_are_partial(self) -> None:
        from genomi.operations.registry import handlers_admin as admin

        for item, status in [
            ({"status": "source_unavailable"}, "partial"),
            ({"status": "completed", "files": {"markers": "/fixture/markers.tsv"}}, "completed"),
            ({"status": "invalid_install"}, "partial"),
            ({"status": "skipped", "reason": "online source"}, "completed"),
            ({"status": "not_applicable"}, "completed"),
            ({"status": "up_to_date", "files": [
                {"status": "up_to_date"}, {"status": "cached", "source_status": {"reachable": False}},
            ]}, "partial"),
        ]:
            with self.subTest(item=item), mock.patch.object(admin.library_manager, "refresh", return_value=item):
                result = admin._install_libraries_step(["fixture"], {})
                self.assertEqual(result["status"], status)

    def test_library_failures_do_not_prevent_later_libraries(self) -> None:
        from genomi.operations.registry import handlers_admin

        with mock.patch.object(
            handlers_admin.library_manager,
            "refresh",
            side_effect=[
                TimeoutError("cellmarker endpoint timed out"),
                {"status": "completed", "library": "pgs-catalog-score-metadata"},
            ],
        ) as refresh:
            result = handlers_admin._install_libraries_step(["cellmarker-human", "pgs-catalog-score-metadata"], {})

        self.assertEqual(result["status"], "partial")
        self.assertEqual(
            [call.args[0] for call in refresh.call_args_list],
            ["cellmarker-human", "pgs-catalog-score-metadata"],
        )
        self.assertEqual(
            result["results"],
            [{"status": "completed", "library": "pgs-catalog-score-metadata"}],
        )
        self.assertEqual(result["errors"][0]["library"], "cellmarker-human")
        self.assertEqual(result["errors"][0]["status"], "install_failed")

    def test_source_unavailable_cached_result_makes_install_partial(self) -> None:
        from genomi.operations.registry import handlers_admin

        with mock.patch.object(
            handlers_admin.library_manager,
            "refresh",
            return_value={
                "status": "cached",
                "library": "cellmarker-human",
                "freshness": "freshness_check_unavailable",
                "source_status": {"reachable": False},
            },
        ):
            result = handlers_admin._install_libraries_step(["cellmarker-human"], {})

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["results"][0]["library"], "cellmarker-human")

def _completed(returncode: int = 0, stdout: str = "", stderr: str = ""):
    import subprocess

    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _git_pull_sequence(*, before: str, after: str, dep_diff: str = "pyproject.toml"):
    """side_effect for handlers_admin._git simulating a clean, fast-forward pull.

    `dep_diff` is the `git diff --name-only` output for the dependency-manifest
    probe that runs after a code-changing pull (empty string = nothing changed).
    """
    responses = iter(
        [
            _completed(stdout=""),          # status --porcelain (clean tree)
            _completed(stdout=before),      # rev-parse HEAD (before)
            _completed(stdout="Updated."),  # pull --ff-only
            _completed(stdout=after),       # rev-parse HEAD (after)
            _completed(stdout=dep_diff),    # diff --name-only -- <manifests>
        ]
    )
    return lambda *args, **kwargs: next(responses)


class GenomiRuntimeDependencySyncTests(GenomiRuntimeTestCase):
    def test_manifest_changing_pull_reconciles_deps_with_pip(self) -> None:
        # A pull that moves HEAD and changes a dependency manifest reconciles
        # deps against the running interpreter — pulled code can otherwise
        # import a package that isn't present.
        from genomi.operations.registry import handlers_admin

        calls: list[list[str]] = []

        def _fake_run(command, **kwargs):
            calls.append(command)
            return _completed(stdout="Successfully installed genomi")

        with mock.patch.object(handlers_admin, "_migrate_stale_genomes", return_value={"skipped": []}), \
             mock.patch.object(handlers_admin, "_runtime_git_repo", return_value=handlers_admin.Path("/tmp/genomi-repo")), \
             mock.patch.object(handlers_admin, "_git", side_effect=_git_pull_sequence(before="aaa", after="bbb")), \
             mock.patch.object(handlers_admin.subprocess, "run", side_effect=_fake_run):
            result = call_operation(
                "genomi.install", {}
            )

        sync = result["runtime_update"]["dependency_sync"]
        self.assertEqual(sync["status"], "completed")
        self.assertEqual(sync["tool"], "pip")
        # Targets the running interpreter, editable, from the repo root.
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:4], [handlers_admin.sys.executable, "-m", "pip", "install"])
        self.assertIn("-e", calls[0])
        self.assertIn("/tmp/genomi-repo", calls[0])

    def test_pull_without_manifest_change_skips_reconcile(self) -> None:
        # Code changed but no dependency manifest did → no installer runs (we
        # don't assume/invoke a package manager when there's nothing to sync).
        from genomi.operations.registry import handlers_admin

        with mock.patch.object(handlers_admin, "_migrate_stale_genomes", return_value={"skipped": []}), \
             mock.patch.object(handlers_admin, "_runtime_git_repo", return_value=handlers_admin.Path("/tmp/genomi-repo")), \
             mock.patch.object(handlers_admin, "_git", side_effect=_git_pull_sequence(before="aaa", after="bbb", dep_diff="")), \
             mock.patch.object(handlers_admin.subprocess, "run", side_effect=AssertionError("no installer must run")):
            result = call_operation(
                "genomi.install", {}
            )

        sync = result["runtime_update"]["dependency_sync"]
        self.assertEqual(sync["status"], "skipped")

    def test_no_op_pull_does_not_reconcile(self) -> None:
        # HEAD unchanged → nothing pulled → no dependency probe at all.
        from genomi.operations.registry import handlers_admin

        with mock.patch.object(handlers_admin, "_migrate_stale_genomes", return_value={"skipped": []}), \
             mock.patch.object(handlers_admin, "_runtime_git_repo", return_value=handlers_admin.Path("/tmp/genomi-repo")), \
             mock.patch.object(handlers_admin, "_git", side_effect=_git_pull_sequence(before="aaa", after="aaa")), \
             mock.patch.object(handlers_admin.subprocess, "run", side_effect=AssertionError("no installer must run")):
            result = call_operation(
                "genomi.install", {}
            )

        runtime_update = result["runtime_update"]
        self.assertEqual(runtime_update["status"], "completed")
        self.assertFalse(runtime_update["changed"])
        self.assertFalse(runtime_update["restart_required"])

    def test_no_usable_installer_is_non_fatal_action_required(self) -> None:
        # PEP 668 base interpreter with no pip and no uv: the install must not
        # abort; it reports action_required with a tool-neutral hint.
        from genomi.operations.registry import handlers_admin

        def _fake_run(command, **kwargs):
            return _completed(returncode=1, stderr="No module named pip")

        with mock.patch.object(handlers_admin, "_migrate_stale_genomes", return_value={"skipped": []}), \
             mock.patch.object(handlers_admin, "_runtime_git_repo", return_value=handlers_admin.Path("/tmp/genomi-repo")), \
             mock.patch.object(handlers_admin, "_git", side_effect=_git_pull_sequence(before="aaa", after="bbb")), \
             mock.patch.object(handlers_admin.shutil, "which", return_value=None), \
             mock.patch.object(handlers_admin.subprocess, "run", side_effect=_fake_run):
            result = call_operation(
                "genomi.install", {}
            )

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["install"]["status"], "completed")
        sync = result["runtime_update"]["dependency_sync"]
        self.assertEqual(sync["status"], "action_required")
        self.assertIn("pip install -e", sync["hint"])


def _load_install_lib():
    """Load scripts/_install_for_agents_lib.py by path (it isn't an importable package)."""
    import importlib.util

    import genomi

    repo_root = Path(genomi.__file__).resolve().parents[2]
    module_path = repo_root / "scripts" / "_install_for_agents_lib.py"
    spec = importlib.util.spec_from_file_location("_genomi_install_lib_under_test", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GenomiShimTests(GenomiRuntimeTestCase):
    def test_shim_does_not_dereference_venv_interpreter_symlink(self) -> None:
        # Regression: a uv/venv python is a symlink to the base interpreter.
        # The shim must point at the venv interpreter as-is; resolving the
        # symlink escapes the venv to a Python without the editable genomi
        # install ("No module named genomi").
        import os

        install_lib = _load_install_lib()

        venv_bin = self.genomi_home / "venv" / "bin"
        venv_bin.mkdir(parents=True, exist_ok=True)
        base_python = self.genomi_home / "base" / "python3"
        base_python.parent.mkdir(parents=True, exist_ok=True)
        base_python.write_text("#!/bin/sh\n", encoding="utf-8")
        venv_python = venv_bin / "python"
        os.symlink(base_python, venv_python)  # venv python -> base interpreter

        with mock.patch.object(install_lib.sys, "executable", str(venv_python)):
            shim = install_lib.install_genomi_command_shim()

        content = shim.read_text(encoding="utf-8")
        self.assertIn(f"exec {venv_python} -m genomi \"$@\"", content.splitlines())


class GenomiInstallHostSkillLinkTests(GenomiRuntimeTestCase):
    def test_install_scope_lists_host_skill_links(self) -> None:
        from genomi.operations.registry import handlers_admin

        scope = handlers_admin._genomi_install_scope()
        self.assertIn("host_skill_links", scope["updates"])
        self.assertIn(
            "host_skill_links_when_packaged_skill_assets_are_unavailable",
            scope["does_not_update"],
        )

    def test_packaged_install_reconciles_bundled_skill_assets(self) -> None:
        from genomi.operations.registry import handlers_admin

        packaged_root = self.genomi_home / "packaged-skills"
        focused = packaged_root / "skills" / "journal"
        focused.mkdir(parents=True)
        (packaged_root / "SKILL.md").write_text("# Genomi\n", encoding="utf-8")
        (focused / "SKILL.md").write_text("# Journal\n", encoding="utf-8")
        codex_root = self.genomi_home / ".codex"
        codex_root.mkdir()

        with mock.patch.object(
            handlers_admin,
            "_resolve_install_skill_root",
            return_value=packaged_root,
        ), mock.patch.object(
            handlers_admin.host_skills,
            "DEFAULT_HOST_SKILL_PARENTS",
            (codex_root / "skills",),
        ):
            result = call_operation("genomi.install", {})

        links = result["host_skill_links"]
        self.assertEqual(links["status"], "completed")
        self.assertEqual(
            (codex_root / "skills" / "genomi").resolve(),
            packaged_root.resolve(),
        )
        self.assertEqual(
            (codex_root / "skills" / "genomi-journal").resolve(),
            focused.resolve(),
        )

    def test_install_reconciles_skill_links_against_runtime_checkout(self) -> None:
        from genomi.operations.registry import handlers_admin

        captured: dict[str, object] = {}

        def _fake_reconcile(source_root, **kwargs):
            captured["source_root"] = source_root
            captured["force"] = kwargs.get("force")
            return {
                "status": "completed",
                "source_root": str(source_root),
                "host_dirs": [],
                "summary": {
                    "host_dir_count": 0,
                    "created": 0,
                    "repaired": 0,
                    "ok": 0,
                    "skipped_conflict": 0,
                    "removed_orphaned": 0,
                },
            }

        repo = handlers_admin.Path("/tmp/genomi-checkout")
        with mock.patch.object(handlers_admin, "_runtime_update_step", return_value={"status": "skipped"}), \
             mock.patch.object(handlers_admin, "_runtime_git_repo", return_value=repo), \
             mock.patch.object(handlers_admin, "_resolve_install_skill_root", return_value=repo), \
             mock.patch.object(handlers_admin.host_skills, "reconcile_host_skill_links", side_effect=_fake_reconcile):
            result = call_operation("genomi.install", {"force": True})

        # The step delegates to the shared reconciler with the checkout root.
        self.assertEqual(captured["source_root"], repo)
        self.assertIs(captured["force"], True)
        self.assertEqual(result["host_skill_links"]["status"], "completed")
