"""genomi.invoke dispatcher contract tests.

The dispatcher is the only MCP-side path from the base tools list to
capability tools. These tests assert its positive behaviours: successful
dispatch into capability handlers, structured errors for unknown tools or
base-tool misuse, and parameter validation forwarded from the underlying
tool's schema.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from genomi.operations import OperationError, call_operation


class GenomiInvokeDispatcherTests(unittest.TestCase):
    def test_invoke_dispatches_to_capability_tool(self) -> None:
        # A well-formed dispatch should reach the underlying handler and
        # surface its validation errors (we use missing params so the
        # underlying handler complains, but we should see THAT error rather
        # than an invoke-layer error).
        with self.assertRaises(OperationError) as raised:
            call_operation(
                "genomi.invoke",
                {"tool": "gnomad.fetch_population_frequency", "params": {}},
            )
        # Underlying tool's own validation should fire — not the dispatcher's.
        self.assertEqual(raised.exception.code, "invalid_params")
        self.assertNotEqual(raised.exception.code, "unknown_operation")
        self.assertNotEqual(raised.exception.code, "tool_not_dispatchable")

    def test_invoke_rejects_unknown_tool_name(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation(
                "genomi.invoke",
                {"tool": "fakecap.no_such_op", "params": {}},
            )
        self.assertEqual(raised.exception.code, "unknown_operation")
        self.assertIn("clinvar", raised.exception.details["operation_namespaces"])

    def test_invoke_unknown_operation_lists_the_namespace_operations(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation("genomi.invoke", {"tool": "ancestry.similarity", "params": {}})
        payload = raised.exception.to_json(operation="genomi.invoke")
        self.assertEqual(payload["status"], "unknown_operation")
        self.assertIn("ancestry.project_pca", payload["available_operations"])
        self.assertTrue(all(name.startswith("ancestry.") for name in payload["available_operations"]))
        self.assertTrue(all(Path(document).is_file() for document in payload["skill_documents"]))
        self.assertIn(
            "unknown_identifier:choose_from_listed_valid_values",
            payload["evidence_envelope"]["guidance"],
        )

    def test_invoke_capability_id_as_tool_lists_its_operations(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation("genomi.invoke", {"tool": "clinvar", "params": {}})
        self.assertEqual(
            raised.exception.details["available_operations"],
            ["clinvar.match_variants", "clinvar.scan_candidates"],
        )

    def test_invoke_rejects_base_capability_tool(self) -> None:
        # Base tools (genomi.* / genomilab.* / journal.*) are in tools/list
        # directly and must not be reached through the dispatcher.
        for name in (
            "genomi.list_resources",
            "genomilab.open_workspace",
            "journal.append_entry",
        ):
            with self.subTest(tool=name):
                with self.assertRaises(OperationError) as raised:
                    call_operation("genomi.invoke", {"tool": name, "params": {}})
                self.assertEqual(raised.exception.code, "tool_not_dispatchable")
                self.assertIn("base tool", raised.exception.message)

    def test_invoke_rejects_missing_or_malformed_arguments(self) -> None:
        for bad_params in (
            {},
            {"tool": ""},
            {"tool": "gnomad.fetch_population_frequency"},
            {"params": {}},
            {"tool": 123, "params": {}},
            {"tool": "gnomad.fetch_population_frequency", "params": "not-an-object"},
        ):
            with self.subTest(params=bad_params):
                with self.assertRaises(OperationError) as raised:
                    call_operation("genomi.invoke", bad_params)
                self.assertEqual(raised.exception.code, "invalid_params")


if __name__ == "__main__":
    unittest.main()
