from __future__ import annotations

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed
from ...capabilities.health_markers import catalog as health_marker_catalog
from ...capabilities.health_markers import operations as health_marker_operations
from ...runtime import liftover
from .agi_access import open_agi
from .coerce import _list_str, _optional_path, _with_context
from .errors import JsonObject, OperationError


def _health_markers_list_domains(_: JsonObject) -> JsonObject:
    return health_marker_operations.list_domains()


def _health_markers_scan_markers(params: JsonObject) -> JsonObject:
    agi_reader = open_agi(
        need=ActiveGenomeIndexNeed.REFERENCE,
        action="genotyping curated health markers from local Active Genome Index artifacts",
        params=params,
    )
    agi_reader.ensure_ready()
    resolved = _with_context(params, reference_fasta=True)
    return health_marker_operations.scan_markers(
        agi_reader,
        genome_build=_agi_marker_build(agi_reader.genome_build),
        domain_ids=_list_str(params, "domain_ids") or None,
        reference_fasta=_optional_path(resolved, "reference_fasta"),
    )


def _agi_marker_build(agi_build: str | None) -> str:
    """Marker coordinates are build-specific, so the scan uses the build the
    Active Genome Index was parsed on and never assumes one."""

    try:
        return liftover.normalize_build(str(agi_build or ""))
    except ValueError as exc:
        raise OperationError(
            "missing_context",
            "The Active Genome Index does not declare a supported genome build.",
            details={
                "agi_genome_build": agi_build,
                "supported_genome_builds": list(health_marker_catalog.SUPPORTED_GENOME_BUILDS),
                "next_actions": [
                    {"action": "reparse_source_with_genome_build", "operation": "genomi.parse_source", "param": "genome_build"}
                ],
            },
        ) from exc
