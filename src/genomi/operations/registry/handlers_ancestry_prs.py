from __future__ import annotations

from contextlib import contextmanager

from ...runtime import context as runtime_context
from ...runtime.context.agi_access import session_read_targets
from ...runtime.parameters.evidence import MIN_EVIDENCE_TIER
from ...runtime.parameters.prs import SKIP_AMBIGUOUS
from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed, ActiveGenomeIndexReader
from ...capabilities.ancestry import overlap as ancestry_overlap
from ...capabilities.ancestry import pca as ancestry_pca
from ...capabilities.ancestry import policy as ancestry_policy
from ...capabilities.ancestry import reference_panels as ancestry_reference_panels
from ...capabilities.ancestry import source_context as ancestry_source_context
from ...capabilities.nutrigenomics import operations as nutrigenomics_operations
from ...capabilities.prs import pgs_catalog as prs_pgs_catalog
from ...capabilities.prs import reference_genotypes as prs_reference_genotypes
from ...capabilities.prs import scorer as prs_scorer
from ...capabilities.prs import scoring_files as prs_scoring_files
from ...capabilities.prs import source_context as prs_source_context
from ...capabilities.prs.term_export import TermExport, TermExportError
from ...capabilities.prs.term_paging import InvalidTermCursor, validate_cursor
from ...evidence import envelope as evidence_envelope
from ...runtime.libraries import manager as library_manager
from .agi_access import open_agi, resolve_agi_record
from .coerce import (
    _bool,
    _int,
    _optional_int,
    _optional_path,
    _optional_str,
    _str,
)
from .errors import JsonObject, OperationError
from .validation import require_params_in_input_schema


def _private_build(agi_reader: ActiveGenomeIndexReader, params: JsonObject) -> str:
    return str(params.get("genome_build") or agi_reader.genome_build or "GRCh38")


def _ancestry_list_reference_panels(_: JsonObject) -> JsonObject:
    return ancestry_reference_panels.list_reference_panels()


def _ancestry_build_source_context(_: JsonObject) -> JsonObject:
    return ancestry_source_context.build_source_context()


def _ancestry_check_sample_overlap(params: JsonObject) -> JsonObject:
    agi_reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="checking sample overlap with an ancestry reference panel", params=params)
    genome_build = ancestry_policy.normalize_build(_private_build(agi_reader, params))
    unsupported = _unsupported_ancestry_build("ancestry.check_sample_overlap", genome_build)
    if unsupported is not None:
        return unsupported
    mismatch = _ancestry_build_mismatch("ancestry.check_sample_overlap", agi_reader, params, genome_build)
    if mismatch is not None:
        return mismatch
    missing = _ancestry_missing_library(
        "ancestry.check_sample_overlap",
        "checking sample overlap with the 1000 Genomes ancestry PCA panel",
        genome_build,
    )
    if missing is not None:
        return missing
    return ancestry_overlap.check_sample_overlap(
        agi_reader,
        genome_build=genome_build,
    )


def _ancestry_project_pca(params: JsonObject) -> JsonObject:
    agi_reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="projecting a sample into ancestry reference-panel PCA space", params=params)
    genome_build = ancestry_policy.normalize_build(_private_build(agi_reader, params))
    unsupported = _unsupported_ancestry_build("ancestry.project_pca", genome_build)
    if unsupported is not None:
        return unsupported
    mismatch = _ancestry_build_mismatch("ancestry.project_pca", agi_reader, params, genome_build)
    if mismatch is not None:
        return mismatch
    missing = _ancestry_missing_library(
        "ancestry.project_pca",
        "projecting a sample into the 1000 Genomes ancestry PCA panel",
        genome_build,
    )
    if missing is not None:
        return missing
    return ancestry_pca.project_sample_pca(
        agi_reader,
        genome_build=genome_build,
        nearest_reference_count=_int(params, "nearest_reference_count", 10),
    )


def _ancestry_estimate_population_context(params: JsonObject) -> JsonObject:
    agi_reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="estimating qualitative ancestry reference-panel similarity", params=params)
    genome_build = ancestry_policy.normalize_build(_private_build(agi_reader, params))
    unsupported = _unsupported_ancestry_build("ancestry.estimate_population_context", genome_build)
    if unsupported is not None:
        return unsupported
    mismatch = _ancestry_build_mismatch("ancestry.estimate_population_context", agi_reader, params, genome_build)
    if mismatch is not None:
        return mismatch
    missing = _ancestry_missing_library(
        "ancestry.estimate_population_context",
        "estimating qualitative 1000 Genomes reference-panel similarity",
        genome_build,
    )
    if missing is not None:
        return missing
    return ancestry_pca.estimate_population_context(
        agi_reader,
        genome_build=genome_build,
        nearest_reference_count=_int(params, "nearest_reference_count", 10),
    )


def _nutrigenomics_list_domains(_: JsonObject) -> JsonObject:
    return nutrigenomics_operations.list_domains()


def _nutrigenomics_build_source_context(_: JsonObject) -> JsonObject:
    return nutrigenomics_operations.build_source_context()


def _nutrigenomics_retrieve_domain_markers(params: JsonObject) -> JsonObject:
    return nutrigenomics_operations.retrieve_domain_markers(
        domain_id=params.get("domain_id"),
        min_evidence_tier=MIN_EVIDENCE_TIER.value(),
        semantic_context=params.get("semantic_context"),
    )


def _nutrigenomics_retrieve_variant_records(params: JsonObject) -> JsonObject:
    return nutrigenomics_operations.retrieve_variant_records(
        rsid=params.get("rsid"),
    )


def _ancestry_missing_library(operation: str, intent: str, genome_build: str) -> JsonObject | None:
    panel_policy = ancestry_policy.panel_for_build(genome_build)
    library = panel_policy.library
    status = library_manager.status(library)
    if status["installed"]:
        return None
    request = library_manager.missing_request(
        library,
        intent=intent,
        operation=operation,
        genome_build=genome_build,
    )
    request["reference_panel"] = {
        "panel_id": panel_policy.panel_id,
        "title": panel_policy.title,
        "library": library,
        "genome_build": panel_policy.genome_build,
        "source_urls": ancestry_source_context.source_urls(),
        "limitations": ancestry_source_context.limitations(),
    }
    return request


def _unsupported_ancestry_build(operation: str, genome_build: str) -> JsonObject | None:
    if genome_build in ancestry_policy.SUPPORTED_BUILDS:
        return None
    result: JsonObject = {
        "status": "out_of_scope_for_input",
        "genome_build": genome_build,
        "supported_genome_builds": list(ancestry_policy.SUPPORTED_BUILDS),
        "personal_context": {"uses_personal_dna": True},
        "next_actions": [
            {
                "action": "use_supported_build",
                "supported_genome_builds": list(ancestry_policy.SUPPORTED_BUILDS),
            }
        ],
    }
    result["evidence_envelope"] = evidence_envelope.not_assessed(
        operation=operation,
        reason="unsupported ancestry genome build",
        query_scope={
            "method": "ancestry_reference_panel",
            "genome_build": genome_build,
            "supported_genome_builds": list(ancestry_policy.SUPPORTED_BUILDS),
        },
        personal_context={"uses_personal_dna": True},
        observations={
            "status": "out_of_scope_for_input",
            "genome_build": genome_build,
            "supported_genome_builds": list(ancestry_policy.SUPPORTED_BUILDS),
        },
        next_actions=result["next_actions"],
        guidance=["out_of_scope_for_input:use_supported_genome_build"],
    )
    return result


def _ancestry_build_mismatch(
    operation: str,
    agi_reader: ActiveGenomeIndexReader,
    params: JsonObject,
    requested_build: str,
) -> JsonObject | None:
    if params.get("genome_build") in (None, "") or not agi_reader.genome_build:
        return None
    agi_build = ancestry_policy.normalize_build(agi_reader.genome_build)
    if agi_build not in ancestry_policy.SUPPORTED_BUILDS or agi_build == requested_build:
        return None
    result: JsonObject = {
        "status": "out_of_scope_for_input",
        "requested_genome_build": requested_build,
        "active_genome_index_genome_build": agi_build,
        "supported_genome_builds": list(ancestry_policy.SUPPORTED_BUILDS),
        "personal_context": {"uses_personal_dna": True},
        "next_actions": [
            {
                "action": "use_active_genome_index_build",
                "genome_build": agi_build,
            }
        ],
    }
    result["evidence_envelope"] = evidence_envelope.not_assessed(
        operation=operation,
        reason="requested genome build conflicts with Active Genome Index metadata",
        query_scope={
            "method": "ancestry_reference_panel",
            "requested_genome_build": requested_build,
            "active_genome_index_genome_build": agi_build,
        },
        personal_context={"uses_personal_dna": True},
        observations={
            "status": "out_of_scope_for_input",
            "requested_genome_build": requested_build,
            "active_genome_index_genome_build": agi_build,
        },
        next_actions=result["next_actions"],
        guidance=["out_of_scope_for_input:use_active_genome_index_genome_build"],
    )
    return result


def _prs_search_scores(params: JsonObject) -> JsonObject:
    return prs_pgs_catalog.search_scores(
        query=_optional_str(params, "query"),
        trait=_optional_str(params, "trait"),
        pgs_id=_optional_str(params, "pgs_id"),
        efo_id=_optional_str(params, "efo_id"),
        limit=_int(params, "limit", 20),
        semantic_context=params.get("semantic_context"),
    )


def _prs_fetch_score_metadata(params: JsonObject) -> JsonObject:
    return prs_pgs_catalog.get_score_metadata(_str(params, "pgs_id"))


def _prs_import_scoring_file(params: JsonObject) -> JsonObject:
    return prs_scoring_files.import_scoring_file(
        pgs_id=_optional_str(params, "pgs_id"),
        genome_build=_str(params, "genome_build", "GRCh38"),
        scoring_file=_optional_path(params, "scoring_file"),
        scoring_url=_optional_str(params, "scoring_url"),
        force=_bool(params, "force"),
    )


def _prs_import_reference_genotypes(params: JsonObject) -> JsonObject:
    return prs_reference_genotypes.import_reference_genotypes(
        pgs_id=_str(params, "pgs_id"),
        genome_build=_str(params, "genome_build", "GRCh38"),
    )


def _prs_list_imported_scores(_: JsonObject) -> JsonObject:
    return prs_scoring_files.list_imported_scores()


def _prs_build_source_context(_: JsonObject) -> JsonObject:
    return prs_source_context.build_source_context()


def _approved_score_target(params: JsonObject, agi_reader: ActiveGenomeIndexReader) -> str:
    """Identify the approved reader's target without disclosing its local path."""
    run = resolve_agi_record(params, require_approved=True)
    if not run:
        raise OperationError("active_genome_index_approval_required", "Approve this genome before reviewing the score.")
    snapshot = agi_reader.verified_snapshot_id or agi_reader.readiness.get("agi_snapshot_id")
    if not snapshot or run.get("agi_snapshot_id") != snapshot:
        raise OperationError("invalid_params", "The genome changed. Start a new score review.")
    return run["agi_id"]


@contextmanager
def _score_publication(params: JsonObject, agi_reader: ActiveGenomeIndexReader):
    """Only publish for the same approved, unrestricted revision used to compute the terms."""
    from .session_gates import outside_read_targets

    with runtime_context.context_authority_lock():
        targets = session_read_targets()
        if targets:
            raise outside_read_targets(targets)
        _approved_score_target(params, agi_reader)
        yield


def _prs_check_score_overlap(params: JsonObject) -> JsonObject:
    require_params_in_input_schema("prs.check_score_overlap", params)
    output = _optional_path(params, "output")
    offset = _optional_int(params, "offset")
    if output and ("cursor" in params or offset not in (None, 0)):
        raise OperationError("invalid_params", "Save the complete selection from the start without a cursor.")
    term_status = _str(params, "term_status", "all")
    order_by = _str(params, "order_by", "score_file")
    if order_by == "absolute_contribution" and term_status != "matched":
        raise OperationError("invalid_params", "Contribution order requires term_status=matched.")
    cursor = params.get("cursor")
    try:
        validate_cursor(cursor, offset)
        agi_reader = open_agi(
            need=ActiveGenomeIndexNeed.REFERENCE,
            action="checking sample overlap with a local polygenic-score file",
            params=params,
        )
        return prs_scorer.check_score_overlap(
            agi_reader,
            agi_id=_approved_score_target(params, agi_reader),
            term_status=term_status,
            order_by=order_by,
            offset=offset,
            cursor=cursor,
            export=TermExport(output, _score_publication(params, agi_reader)) if output else None,
            limit=_int(params, "limit", 10),
            pgs_id=_optional_str(params, "pgs_id"),
            score_dir=_optional_path(params, "score_dir"),
            genome_build=_private_build(agi_reader, params),
            skip_ambiguous_palindromic=SKIP_AMBIGUOUS.value(),
        )
    except TermExportError as exc:
        raise OperationError("score_export_failed", str(exc)) from exc
    except InvalidTermCursor as exc:
        raise OperationError(
            "invalid_params",
            "This cursor does not match the session, approved genome, selection or current score evidence. "
            "Restart without cursor or offset.",
            details={"next_actions": [{"action": "restart_score_audit", "operation": "prs.check_score_overlap"}]},
        ) from exc


def _prs_calculate_score(params: JsonObject) -> JsonObject:
    require_params_in_input_schema("prs.calculate_score", params)
    agi_reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="calculating a polygenic score from local Active Genome Index artifacts", params=params)
    return prs_scorer.calculate_score(
        agi_reader,
        pgs_id=_optional_str(params, "pgs_id"),
        score_dir=_optional_path(params, "score_dir"),
        genome_build=_private_build(agi_reader, params),
        skip_ambiguous_palindromic=SKIP_AMBIGUOUS.value(),
    )
