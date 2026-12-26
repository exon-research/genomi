from __future__ import annotations

from pathlib import Path

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed, ActiveGenomeIndexReader
from ...capabilities.clinvar import static_annotation
from ...capabilities.rare_variants import secondary_findings, triage
from ...evidence.store import clinvar_records
from ...runtime.paths import CLINVAR_MATCHES_NAME
from .agi_access import evidence_store_target, open_agi
from .coerce import _float, _int, _list_str, _path, _str, _with_context
from .errors import JsonObject, OperationError


def _rare_variants_triage_candidates(params: JsonObject) -> JsonObject:
    hpo_ids = _list_str(params, "hpo_ids")
    refused = triage.out_of_scope_hpo_ids(hpo_ids)
    if refused is not None:
        return refused
    max_population_frequency = _float(params, "max_population_frequency", 0.01)
    if not 0 < max_population_frequency <= triage.MAX_ALLOWED_POPULATION_FREQUENCY:
        raise OperationError(
            "invalid_params",
            f"max_population_frequency must be above 0 and at most {triage.MAX_ALLOWED_POPULATION_FREQUENCY}",
        )
    limit = _int(params, "limit", 50)
    if limit < 1:
        raise OperationError("invalid_params", "limit must be at least 1")
    agi_reader = open_agi(
        need=ActiveGenomeIndexNeed.VARIANT,
        action="triaging rare variants from local Active Genome Index artifacts",
        params=params,
    )
    resolved, materialized = _materialized_clinvar_matches(
        agi_reader,
        params,
        operation=triage.TRIAGE_OPERATION,
        intent="rare-variant triage for this Active Genome Index",
    )
    if materialized.get("status") in {"requires_library_install", "source_unavailable"}:
        return materialized
    agi_id, custom_db = evidence_store_target(params, agi_reader)
    return triage.triage_candidates(
        agi_reader=agi_reader,
        agi_id=agi_id,
        custom_db=custom_db,
        matches_path=Path(str(materialized["output"])),
        evidence_db=_path(resolved, "db"),
        release=_matched_release(resolved, materialized),
        match_stats=materialized["stats"],
        genome_build=_str(resolved, "genome_build", "GRCh38"),
        hpo_ids=hpo_ids,
        max_population_frequency=max_population_frequency,
        limit=limit,
    )


def _rare_variants_screen_secondary_findings(params: JsonObject) -> JsonObject:
    # need=REFERENCE: a listed variant counts as assessed only where the index
    # holds a call, which for sequencing sources includes reference blocks.
    agi_reader = open_agi(
        need=ActiveGenomeIndexNeed.REFERENCE,
        action="screening ACMG secondary-findings genes from local Active Genome Index artifacts",
        params=params,
    )
    agi_reader.ensure_ready()
    resolved, materialized = _materialized_clinvar_matches(
        agi_reader,
        params,
        operation=secondary_findings.SCREEN_OPERATION,
        intent="the ACMG secondary-findings screen of this Active Genome Index",
    )
    if materialized.get("status") in {"requires_library_install", "source_unavailable"}:
        return materialized
    agi_id, custom_db = evidence_store_target(params, agi_reader)
    inputs = dict(
        matches_path=Path(str(materialized["output"])), evidence_db=_path(resolved, "db"),
        release=_matched_release(resolved, materialized), genome_build=_str(resolved, "genome_build", "GRCh38"),
        agi_id=agi_id, custom_db=custom_db,
    )
    if "fastq_pair" not in params:
        return secondary_findings.screen_secondary_findings(agi_reader, **inputs)
    from ...active_genome_index.paired_windows import local_pair

    try:
        local_pair(params["fastq_pair"])
        result = secondary_findings.screen_secondary_findings(agi_reader, fastq_pair=params["fastq_pair"], **inputs)
    except OperationError:
        raise
    except Exception as exc:
        import re

        reason = str(exc) if isinstance(exc, ValueError) else ""
        if not re.fullmatch(r"[a-z][a-z_]{1,80}", reason):
            reason = "invalid_review_input"
        raise OperationError("read_review_failed", "Unable to verify targeted read support.",
                             details={"reason": reason}) from None
    current = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="returning read support", params=params)
    if current.verified_snapshot_id != agi_reader.verified_snapshot_id:
        raise OperationError("background_job_context_changed", "The approved snapshot changed.")
    return result


def _rare_variants_list_secondary_findings_genes(_: JsonObject) -> JsonObject:
    return secondary_findings.list_secondary_findings_genes()


def _matched_release(resolved: JsonObject, materialized: JsonObject) -> JsonObject:
    try:
        return clinvar_records.imported_clinvar_release(_path(resolved, "db"), matched=materialized["clinvar_evidence"])
    except clinvar_records.ClinVarReleaseChanged as exc:
        raise OperationError("source_unavailable", "ClinVar changed after matching. Retry with the current library.") from exc


def _materialized_clinvar_matches(
    agi_reader: ActiveGenomeIndexReader, params: JsonObject, *, operation: str, intent: str
) -> tuple[JsonObject, JsonObject]:
    """Match this genome against the installed ClinVar release, reusing a current match file.

    Returns the resolved call context and either the match result or the
    install request for a missing ClinVar library.
    """

    resolved = _with_context(params, db=True, matches=True, genome_build=True, allow_shared_db_without_vcf=False)
    matches_path = Path(str(resolved.get("matches") or agi_reader.agi_path.with_name(CLINVAR_MATCHES_NAME)))
    materialized = static_annotation.match_static_clinvar_from_active_genome_index(
        agi_reader,
        evidence_db=_path(resolved, "db"),
        output=matches_path,
        genome_build=_str(resolved, "genome_build", "GRCh38"),
        operation=operation,
        intent=intent,
    )
    return resolved, materialized
