from __future__ import annotations

from datetime import date

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed, ActiveGenomeIndexReader
from ...capabilities.health_markers import catalog as health_marker_catalog
from ...capabilities.health_markers import measurement_catalog, measurement_intake, measurement_pairing
from ...capabilities.health_markers import operations as health_marker_operations
from ...capabilities.health_markers.review import genome_review
from ...runtime import liftover
from .agi_access import open_agi, require_uncapped_callset
from .coerce import _list_str, _optional_path, _with_context
from .errors import JsonObject, OperationError
from .handlers_clinvar import scan_agi_candidates


def _health_markers_list_domains(_: JsonObject) -> JsonObject:
    return health_marker_operations.list_domains()


def _open_personal_genome(params: JsonObject, *, complete_callset: bool = False) -> ActiveGenomeIndexReader:
    agi_reader = open_agi(
        need=ActiveGenomeIndexNeed.REFERENCE, action="reviewing personal genome findings", params=params,
    )
    if complete_callset:
        require_uncapped_callset(agi_reader)
    else:
        agi_reader.ensure_ready()
    return agi_reader


def _health_markers_review_genome(params: JsonObject) -> JsonObject:
    agi_reader = _open_personal_genome(params, complete_callset=True)
    build = _agi_marker_build(agi_reader.genome_build)
    resolved = _with_context(params, reference_fasta=True)
    markers = health_marker_operations.scan_markers(
        agi_reader, genome_build=build, reference_fasta=_optional_path(resolved, "reference_fasta"),
    )
    # Do not materialize matches or request a library for a suspect assembly.
    mismatch = markers["evidence_envelope"]["observations"].get("markers_read_at_other_build_coordinates")
    scan = None if mismatch else scan_agi_candidates(agi_reader, {"genome_build": build})
    return genome_review(
        markers, scan, agi_snapshot_id=agi_reader.verified_snapshot_id, agi_callset_scope=agi_reader.callset_scope(),
    )


def _health_markers_scan_markers(params: JsonObject) -> JsonObject:
    agi_reader = _open_personal_genome(params)
    resolved = _with_context(params, reference_fasta=True)
    return health_marker_operations.scan_markers(
        agi_reader,
        genome_build=_agi_marker_build(agi_reader.genome_build),
        domain_ids=_list_str(params, "domain_ids") or None,
        reference_fasta=_optional_path(resolved, "reference_fasta"),
    )


def _health_markers_relate_measurements(params: JsonObject) -> JsonObject:
    measurements = params.get("measurements")
    if not isinstance(measurements, list) or not measurements:
        raise OperationError("invalid_params", "measurements must be a non-empty array")
    if len(measurements) > measurement_catalog.MAX_MEASUREMENTS:
        raise OperationError(
            "invalid_params",
            f"measurements holds more than {measurement_catalog.MAX_MEASUREMENTS} entries",
            details={"max_measurements": measurement_catalog.MAX_MEASUREMENTS},
        )
    accepted, refused = measurement_intake.validate_measurements(measurements, today=date.today())
    if not accepted:
        # Nothing is inside the declared scope, so no genome is read.
        return measurement_pairing.refuse_measurements(refused)
    agi_reader = _open_personal_genome(params)
    resolved = _with_context(params, reference_fasta=True)
    return measurement_pairing.relate_measurements(
        agi_reader,
        genome_build=_agi_marker_build(agi_reader.genome_build),
        accepted=accepted,
        refused=refused,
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
