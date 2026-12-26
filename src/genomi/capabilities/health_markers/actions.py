"""Public and single-genome continuations for curated markers."""

from __future__ import annotations

from typing import Any

from ...runtime.parameters.observations import GROUPS

LIST_DOMAINS_OPERATION = "health_markers.list_domains"
SCAN_MARKERS_OPERATION = "health_markers.scan_markers"
RELATE_MEASUREMENTS_OPERATION = "health_markers.relate_measurements"


def marker_effect_action(domain_ids: list[str], *, agi_id: str | None) -> dict[str, Any]:
    """Only a single approved genome can turn an evidence lookup into a scan."""

    return {
        "action": "read_curated_marker_effect",
        "operation": SCAN_MARKERS_OPERATION if agi_id else LIST_DOMAINS_OPERATION,
        "params": {"domain_ids": domain_ids, **(_marker_read_params(agi_id) if agi_id else {})},
    }


def public_marker_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A failed genotype assessment can still point to the public marker records."""

    return [
        marker_effect_action(action["params"]["domain_ids"], agi_id=None)
        for action in actions if action["action"] == "read_curated_marker_effect"
    ]


def measurement_action(analytes: list[str], *, agi_id: str) -> dict[str, Any]:
    return {
        "action": "relate_user_supplied_measurements",
        "operation": RELATE_MEASUREMENTS_OPERATION,
        "params": _marker_read_params(agi_id),
        "missing_inputs": ["measurements"],
        "analytes": analytes,
    }


def _marker_read_params(agi_id: str) -> dict[str, Any]:
    """Only the genotype thresholds are shared by variant and marker reads."""

    return {"agi_id": agi_id, **{p.name: p.value() for p in GROUPS["genotype_quality"]}}
