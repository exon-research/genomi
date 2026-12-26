"""Directed follow-ups for a single approved genome with stale ClinVar evidence."""

from __future__ import annotations

from typing import Any


def refresh_matches_action(*, agi_id: str, genome_build: str, requires_db: bool = False) -> dict[str, Any]:
    """Leave execution, approval and resolution of local artifacts to the next request."""
    return {
        "action": "refresh_genome_matches",
        "operation": "clinvar.match_variants",
        "params": {"agi_id": agi_id, "genome_build": genome_build},
        **({"required_params": ["db"]} if requires_db else {}),
    }
