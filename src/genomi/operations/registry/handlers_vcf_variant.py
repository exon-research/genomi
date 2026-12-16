from __future__ import annotations

from pathlib import Path

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed
from ...capabilities.clinvar import static_annotation
from ...capabilities.variant import effect_prediction, rsid_coordinates, variant_lookup
from ...runtime import context as runtime_context
from . import clinvar_library_gap
from .agi_access import open_agi
from .coerce import (
    _bool,
    _default_genome_build_from_approved_agi,
    _float,
    _int,
    _optional_int,
    _optional_path,
    _optional_str,
    _str,
    _with_context,
)
from .errors import JsonObject, OperationError
from .execution import current_execution_context


def _agi_build_reference_pass(params: JsonObject) -> JsonObject:
    """Phase B of a two-phase gVCF parse: append the reference-block tail to a
    variants_ready Active Genome Index and flip it to completed.

    This is an internal continuation launched as a detached background job by
    parse_source — not a user-facing capability. It needs only the index path;
    the canonical source is resolved from the index's own metadata.
    """
    from ...active_genome_index.source_intake.vcf import finish_reference_pass

    agi_path = _optional_path(params, "agi_path")
    if agi_path is None:
        raise OperationError(
            "invalid_params",
            "active_genome_index.build_reference_pass requires agi_path",
        )
    result, snapshot = finish_reference_pass(agi_path, _optional_int(params, "parallel_workers"))
    if snapshot:
        from ...runtime.context.agi_originals import placement_action
        from ...runtime.context.agi_preservation import preservation_receipt
        from .handlers_admin_next_actions import with_next_action

        # Phase A was provisional. Deliver the durable identity and actual
        # retained evidence only if this session still selects that snapshot.
        run = runtime_context.active_accessible_agi_record()
        if run and run.get("agi_snapshot_id") == snapshot:
            result["agi_snapshot_id"] = snapshot
            result["preservation"] = preservation_receipt(runtime_context.describe_agi_record(run))
            result["storage"] = {"agi_snapshot_bytes": Path(run["agi_path"]).stat().st_size}
            if action := placement_action(snapshot):
                result = with_next_action(result, action)
    return result


def _agi_summary(params: JsonObject) -> JsonObject:
    # Auth-gate only (need=NONE): the QC/summary capabilities build the Active
    # Genome Index on demand, so they must not be blocked by a readiness gate.
    reader = open_agi(need=ActiveGenomeIndexNeed.NONE, action="reading Active Genome Index artifacts", params=params)
    resolved = _with_context(params, db=True, allow_shared_db_without_vcf=False)
    result = static_annotation.summarize_static_state_from_agi(
        reader.agi_path,
        evidence_db=_optional_path(resolved, "db"),
    )
    if reader.agi_path.exists() and (evidence := reader.multi_evidence()):
        result["combined_evidence"] = evidence
    if reader.verified_snapshot_id:
        from ...runtime.context.agi_preservation import summary_receipt
        from .agi_access import resolve_agi_record

        run = resolve_agi_record(params, require_approved=True)
        if run and run.get("agi_snapshot_id") == reader.verified_snapshot_id:
            result["preservation"] = summary_receipt(run, reader, result.get("combined_evidence", {}))
    return result


def _agi_qc(params: JsonObject) -> JsonObject:
    reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="reading Active Genome Index artifacts", params=params)
    reader.ensure_ready()
    resolved = _with_context(params, db=True, genome_build=True, allow_shared_db_without_vcf=False)
    # reference_pending stamped by the chokepoint: callset QC keys "has
    # reference blocks" / absence-allowed off reference rows, so its
    # classification is provisional until the reference tail (Phase B) lands.
    return static_annotation.run_static_sample_qc_from_agi(
        reader.agi_path,
        evidence_db=_optional_path(resolved, "db"),
        output=_optional_path(params, "output"),
        genome_build=_str(resolved, "genome_build", "auto"),
        scan_records=_int(params, "scan_records", 1000),
    )


def _agi_genotype_support(params: JsonObject) -> JsonObject:
    if _str(params, "ref").upper() == _str(params, "alt").upper():
        raise OperationError("invalid_params", "A target allele requires distinct REF and ALT values")
    reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="reading Active Genome Index artifacts", params=params)
    reader.ensure_ready()
    resolved = _with_context(params, db=True, reference_fasta=True, genome_build=True, allow_shared_db_without_vcf=False)
    result = static_annotation.run_static_genotype_support_from_agi(
        reader.agi_path,
        _str(params, "chrom"),
        _int(params, "pos"),
        _str(params, "ref"),
        _str(params, "alt"),
        evidence_db=_optional_path(resolved, "db"),
        output=_optional_path(params, "output"),
        genome_build=_str(resolved, "genome_build", "auto"),
        reference_fasta=_optional_path(resolved, "reference_fasta"),
        min_depth=_int(params, "min_depth", 10),
        min_genotype_quality=_int(params, "min_gq", 20),
    )
    if reader.verified_snapshot_id:
        result["agi_snapshot_id"] = reader.verified_snapshot_id
    if panels := reader.allele_read_evidence(
        _str(params, "chrom"), _int(params, "pos"), _str(params, "ref"), _str(params, "alt")
    ):
        result["read_panels"] = panels
    if tracks := reader.position_evidence(_str(params, "chrom"), _int(params, "pos")):
        result["genome_tracks"] = tracks
    return result


def _agi_callability(params: JsonObject) -> JsonObject:
    reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="reading Active Genome Index artifacts", params=params)
    reader.ensure_ready()
    resolved = _with_context(params, db=True, genome_build=True, allow_shared_db_without_vcf=False)
    result = static_annotation.run_static_callability_from_agi(
        reader.agi_path,
        _str(params, "region"),
        evidence_db=_optional_path(resolved, "db"),
        output=_optional_path(params, "output"),
        genome_build=_str(resolved, "genome_build", "auto"),
        min_depth=_int(params, "min_depth", 10),
        min_genotype_quality=_int(params, "min_genotype_quality", 20),
        min_covered_fraction=_float(params, "min_covered_fraction", 0.95),
        limit=_int(params, "limit", 5000),
    )
    if result.get("chrom") and (evidence := reader.multi_evidence(
        result["chrom"], result["start"], result["end"], limit=min(5000, max(1, _int(params, "limit", 100)))
    )):
        result["combined_evidence"] = evidence
    if reader.verified_snapshot_id:
        result["agi_snapshot_id"] = reader.verified_snapshot_id
    return result


def _variant_fetch_rsid_coordinates(params: JsonObject) -> JsonObject:
    rsid = _str(params, "rsid").strip().lower()
    if not rsid_coordinates.is_rsid(rsid):
        raise OperationError(
            "invalid_params",
            "rsid must be a dbSNP identifier such as rs429358",
            details={"rsid": rsid},
        )
    genome_build = _str(params, "genome_build", _default_genome_build_from_approved_agi(params) or "GRCh38")
    if genome_build not in rsid_coordinates.LIBRARY_BY_GENOME_BUILD:
        raise OperationError(
            "invalid_params",
            "genome_build is outside the builds this lookup serves",
            details={"genome_build": genome_build, "supported_genome_builds": list(rsid_coordinates.LIBRARY_BY_GENOME_BUILD)},
        )
    return rsid_coordinates.fetch_rsid_coordinates(rsid, genome_build=genome_build)


def _variant_fetch_effect_predictions(params: JsonObject) -> JsonObject:
    genome_build = _str(params, "genome_build", _default_genome_build_from_approved_agi(params) or "GRCh38")
    try:
        return effect_prediction.fetch_effect_predictions(params.get("variants"), genome_build=genome_build)
    except effect_prediction.VariantInputError as exc:
        raise OperationError("invalid_params", str(exc), details=exc.details) from exc


def _variant_lookup(params: JsonObject) -> JsonObject:
    execution_context = current_execution_context()
    read_lease = (
        execution_context.agi_read_lease
        if execution_context is not None
        else None
    )
    if read_lease is not None:
        bound_agi_id = str(read_lease.agi_record.get("agi_id") or "")
        reader = open_agi(
            need=ActiveGenomeIndexNeed.VARIANT,
            action="reading the execution context's Active Genome Index slice",
            params=params,
            agi_id=bound_agi_id,
        )
        genome_build = _str(params, "genome_build", str(read_lease.agi_record.get("genome_build") or "GRCh38"))
        result = variant_lookup.lookup_variant(
            query=_optional_str(params, "query"),
            rsid=_optional_str(params, "rsid"),
            chrom=_optional_str(params, "chrom"),
            pos=_optional_int(params, "pos"),
            ref=_optional_str(params, "ref"),
            alt=_optional_str(params, "alt"),
            region=_optional_str(params, "region"),
            genome_build=genome_build,
            agi_id=bound_agi_id,
            include_active_genome_index=True,
            include_known_active_genome_indexes=False,
            include_fail=_bool(params, "include_fail"),
            limit=_int(params, "limit", 20) or 20,
            bound_agi_reader=reader,
            bound_agi_record=dict(read_lease.agi_record),
            bound_agi_selection=read_lease.selection,
            clinvar_library_installed=clinvar_library_gap.missing_clinvar_library(genome_build) is None,
        )
        return _with_clinvar_gap_noted(result, genome_build)

    named_agi = params.get("agi_id")
    include_known_active_genome_indexes = _bool(params, "include_known_active_genome_indexes")
    include_active_genome_index = _bool(
        params,
        "include_active_genome_index",
        runtime_context.agi_access_approved() and not bool(named_agi),
    )
    if named_agi and not runtime_context.agi_access_approved(str(named_agi)):
        raise OperationError(
            "active_genome_index_approval_required",
            "Explicit user approval is required before reading that Active Genome Index. After approval, call active_genome_index.approve_access for the target agi_id.",
        )
    if (include_known_active_genome_indexes or include_active_genome_index) and not runtime_context.agi_access_approved():
        raise OperationError(
            "active_genome_index_approval_required",
            (
                "Explicit user approval is required before reading parsed Active Genome Index artifacts. "
                "After the user approves Active Genome Index access for this chat, call active_genome_index.approve_access."
            ),
        )
    genome_build = _str(params, "genome_build", "auto")
    if genome_build.lower() == "auto":
        genome_build = _default_genome_build_from_approved_agi(params) or "GRCh38"
    result = variant_lookup.lookup_variant(
        query=params.get("query"),
        rsid=params.get("rsid"),
        chrom=params.get("chrom"),
        pos=params.get("pos"),
        ref=params.get("ref"),
        alt=params.get("alt"),
        region=params.get("region"),
        genome_build=genome_build,
        db=params.get("db"),
        shared_db=params.get("shared_db"),
        agi_id=named_agi,
        include_active_genome_index=include_active_genome_index,
        include_known_active_genome_indexes=include_known_active_genome_indexes,
        include_fail=_bool(params, "include_fail"),
        limit=_int(params, "limit", 20),
        clinvar_library_installed=clinvar_library_gap.missing_clinvar_library(genome_build) is None,
    )
    return _with_clinvar_gap_noted(result, genome_build)


def _with_clinvar_gap_noted(result: JsonObject, genome_build: str) -> JsonObject:
    """Say when a lookup's empty ClinVar sections come from a library that is not installed."""

    public_context = result.get("public_context") or {}
    if not any(public_context.get(key) for key in ("clinvar_by_rsid", "clinvar_by_allele", "clinvar_by_locus")):
        library = clinvar_library_gap.missing_clinvar_library(genome_build)
        if library is not None:
            clinvar_library_gap.note_missing_clinvar_library(result, library)
    return result
