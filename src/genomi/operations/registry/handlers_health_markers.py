from __future__ import annotations

from datetime import date

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed, ActiveGenomeIndexReader
from ...capabilities.clinvar.inventory import REVIEW_ROWS
from ...capabilities.health_markers import catalog as health_marker_catalog
from ...capabilities.health_markers import measurement_catalog, measurement_intake, measurement_pairing
from ...capabilities.health_markers import operations as health_marker_operations
from ...capabilities.health_markers.review import genome_review
from ...runtime import liftover
from .agi_access import approved_agi_record, open_agi
from .coerce import _optional_path, _with_context
from .errors import JsonObject, OperationError
from .handlers_clinvar import scan_agi_candidates


def _domain_ids(params: JsonObject) -> list[str] | None:
    if "domain_ids" not in params:
        return None
    selected = params["domain_ids"]
    if not isinstance(selected, list) or not selected or not all(isinstance(item, str) for item in selected):
        raise OperationError("invalid_params", "domain_ids must be a non-empty array of strings")
    return selected


def _health_markers_list_domains(params: JsonObject) -> JsonObject:
    if params.keys() - {"domain_ids"}:
        raise OperationError("invalid_params", "The public marker catalog accepts only domain_ids.")
    return health_marker_operations.list_domains(_domain_ids(params))


def _open_personal_genome(params: JsonObject) -> tuple[ActiveGenomeIndexReader, JsonObject]:
    for selector in ("agi_id", "agi_path"):
        if selector in params and (not isinstance(params[selector], str) or not params[selector].strip()):
            raise OperationError("invalid_params", f"{selector} must be a non-empty string")
    agi_reader = open_agi(
        need=ActiveGenomeIndexNeed.REFERENCE, action="reviewing personal genome findings", params=params,
    )
    agi_reader.ensure_ready()
    agi_id = approved_agi_record(params, agi_reader)["agi_id"]
    resolved = _with_context({"agi_id": agi_id, "reference_fasta": params.get("reference_fasta")}, reference_fasta=True)
    return agi_reader, {
        "agi_id": agi_id,
        "genome_build": _agi_marker_build(agi_reader.genome_build),
        "reference_fasta": _optional_path(resolved, "reference_fasta"),
    }


def _health_markers_review_genome(params: JsonObject) -> JsonObject:
    agi_reader, context = _open_personal_genome(params)
    markers = health_marker_operations.scan_markers(agi_reader, **context)
    # Do not materialize matches or request a library for a suspect assembly.
    mismatch = markers["evidence_envelope"]["observations"].get("markers_read_at_other_build_coordinates")
    scan = None if mismatch else scan_agi_candidates(
        agi_reader, {"genome_build": context["genome_build"], "agi_id": context["agi_id"]}, row_budget=REVIEW_ROWS,
    )
    return genome_review(
        markers, scan, agi_snapshot_id=agi_reader.verified_snapshot_id, agi_callset_scope=agi_reader.callset_scope(),
    )


def _health_markers_scan_markers(params: JsonObject) -> JsonObject:
    domain_ids = _domain_ids(params)
    agi_reader, context = _open_personal_genome(params)
    return health_marker_operations.scan_markers(agi_reader, domain_ids=domain_ids, **context)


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
    agi_reader, context = _open_personal_genome(params)
    return measurement_pairing.relate_measurements(agi_reader, accepted=accepted, refused=refused, **context)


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
