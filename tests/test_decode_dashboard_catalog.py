from __future__ import annotations

import json
import unittest

from genomi.capabilities.decode import dashboard as decode_dashboard
from genomi.operations import (
    OPERATIONS,
    TOOL_CATALOG,
)

_DECODE_BUILDER_PATCH = (
    "genomi.operations.registry.handlers_screen_journal."
    "decode_evidence_builder.build_dashboard_evidence"
)


def _extract_evidence(html: str) -> dict:
    marker = "window.__GENOMI_DASHBOARD__"
    assignment_index = html.find(marker)
    assert assignment_index >= 0, "no __GENOMI_DASHBOARD__ block in HTML"
    json_start = html.find("{", assignment_index)
    assert json_start >= 0, "no __GENOMI_DASHBOARD__ object in HTML"
    parsed, _end = json.JSONDecoder().raw_decode(html[json_start:].replace("<\\/", "</"))
    assert isinstance(parsed, dict), "__GENOMI_DASHBOARD__ is not an object"
    return parsed


def _replace_evidence(html: str, evidence: dict) -> str:
    marker = "window.__GENOMI_DASHBOARD__"
    assignment_index = html.find(marker)
    assert assignment_index >= 0, "no __GENOMI_DASHBOARD__ block in HTML"
    json_start = html.find("{", assignment_index)
    assert json_start >= 0, "no __GENOMI_DASHBOARD__ object in HTML"
    _parsed, json_end = json.JSONDecoder().raw_decode(html[json_start:].replace("<\\/", "</"))
    blob = json.dumps(evidence, ensure_ascii=False).replace("</", "<\\/")
    return html[:json_start] + blob + html[json_start + json_end:]


def _panel_keys(payload: dict) -> set[str]:
    return {key for key in payload if key in decode_dashboard.PANEL_KEYS}


NAV_LABELS = (
    "Overview",
    "Variants",
    "Pharmacogenomics",
    "Risk Review",
    "Ancestry",
    "Nutrigenomics",
)


class DashboardCatalogTests(unittest.TestCase):
    def test_dashboard_in_base_catalog(self) -> None:
        names = {op.name for op in OPERATIONS}
        self.assertIn("decode.render_dashboard", names)
        self.assertIn("decode", TOOL_CATALOG["capability_order"])
        self.assertIn("decode", TOOL_CATALOG["namespace_order"])
        self.assertIn("decode", TOOL_CATALOG["capabilities"])
        decode_cap = TOOL_CATALOG["capabilities"]["decode"]
        self.assertIn("decode.render_dashboard", decode_cap["entry_operations"])
        render_operation = next(op for op in OPERATIONS if op.name == "decode.render_dashboard")
        schema_props = render_operation.input_schema["properties"]
        from genomi.runtime.research_parameters import declared_controls
        operations = {op.name: op for op in OPERATIONS}
        expected = {}
        for child in ("clinvar.scan_candidates", "prs.calculate_score", "ancestry.estimate_population_context",
                      "health_markers.scan_markers", "pharmacogenomics.review_medication",
                      "nutrigenomics.retrieve_domain_markers"):
            expected.update(declared_controls(operations[child].input_schema["properties"]))
        for name in ("decode.render_dashboard", "decode.build_dashboard_evidence"):
            self.assertEqual(declared_controls(operations[name].input_schema["properties"]), expected)
        self.assertEqual(
            set(schema_props) - set(expected),
            {
                "nutrigenomics_domain_ids",
                "output",
                "panels",
                "pgx_review_target_limit",
                "pgx_review_targets",
                "risk_review_types",
                "risk_score_ids",
                "risk_score_limit",
            },
        )
        risk_review = schema_props["risk_review_types"]
        self.assertEqual(risk_review["default"], ["carrier_review", "observed_condition_review"])
        self.assertEqual(
            set(risk_review["items"]["enum"]),
            {"carrier_review", "observed_condition_review", "rare_disease", "cancer_risk"},
        )

        self.assertEqual(schema_props["min_depth"]["default"], 10)
        self.assertEqual(schema_props["min_score_overlap"]["default"], 0.1)
