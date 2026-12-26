"""Operation handlers for offline personal variant effect prediction matching and query."""

from __future__ import annotations

from pathlib import Path

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed
from ...capabilities.variant import effect_prediction
from ...runtime.paths import CLINVAR_MATCHES_NAME, EVIDENCE_DB_NAME
from .agi_access import approved_agi_record, open_agi
from .coerce import _bool, _float, _int, _optional_int, _optional_str, _str
from .errors import JsonObject, OperationError


def _variant_materialize_effect_predictions(params: JsonObject) -> JsonObject:
    model = _str(params, "model", "alphagenome_avi")
    force = _bool(params, "force", False)
    chromosomes = _optional_string_list(params, "chromosomes", max_items=24)
    parallel_workers = _optional_int(params, "parallel_workers")
    if parallel_workers is not None and not 1 <= parallel_workers <= effect_prediction.MAX_PARALLEL_WORKERS:
        raise OperationError(
            "invalid_params",
            f"parallel_workers must be between 1 and {effect_prediction.MAX_PARALLEL_WORKERS}",
        )

    reader = open_agi(
        need=ActiveGenomeIndexNeed.VARIANT,
        action="materializing personal variant effect predictions",
        params=params,
    )
    reader.ensure_ready()
    agi_record = approved_agi_record(params, reader)
    agi_work_dir = _require_agi_work_dir(
        agi_record,
        action="materializing personal variant effect predictions",
    )
    genome_build = _optional_str(params, "genome_build")
    try:
        result = effect_prediction.materialize_effect_predictions(
            reader,
            agi_work_dir=agi_work_dir,
            model=model,
            genome_build=genome_build,
            chromosomes=chromosomes,
            parallel_workers=parallel_workers,
            force=force,
            remove_shared_download=_bool(params, "remove_shared_download"),
        )
        return _bind_actions(result, agi_record["agi_id"])
    except ValueError as exc:
        raise OperationError("invalid_params", str(exc)) from exc


def _variant_query_effect_predictions(params: JsonObject) -> JsonObject:
    model = _str(params, "model", "alphagenome_avi")
    min_phred = _float(params, "min_phred", effect_prediction.DEFAULT_MIN_PHRED)
    if not 0.0 <= min_phred <= 100.0:
        raise OperationError("invalid_params", "min_phred must be between 0 and 100")

    min_raw_score: float | None = None
    if params.get("min_raw_score") is not None:
        min_raw_score = _float(params, "min_raw_score", 0.0)
        if not -10.0 <= min_raw_score <= 20.0:
            raise OperationError("invalid_params", "min_raw_score must be between -10 and 20")

    pass_only = _bool(params, "pass_only", True)
    include_unreported_quality = _bool(params, "include_unreported_quality", False)
    chrom = _optional_str(params, "chrom")
    region = _optional_str(params, "region")
    genes = _optional_gene_list(params)
    gene_flank_bp = _int(params, "gene_flank_bp", 0)
    if not 0 <= gene_flank_bp <= effect_prediction.MAX_GENE_FLANK_BP:
        raise OperationError(
            "invalid_params",
            f"gene_flank_bp must be between 0 and {effect_prediction.MAX_GENE_FLANK_BP}",
        )

    max_gene_loeuf: float | None = None
    if params.get("max_gene_loeuf") is not None:
        max_gene_loeuf = _float(params, "max_gene_loeuf", 0.35)
        if not 0.0 <= max_gene_loeuf <= 2.0:
            raise OperationError("invalid_params", "max_gene_loeuf must be between 0 and 2")

    regulatory_only = _bool(params, "regulatory_only", False)

    clinvar_filter = _str(params, "clinvar_filter", "any")
    if clinvar_filter not in effect_prediction.CLINVAR_FILTERS:
        raise OperationError(
            "invalid_params",
            f"clinvar_filter must be one of {', '.join(effect_prediction.CLINVAR_FILTERS)}",
        )

    max_population_frequency: float | None = None
    if params.get("max_population_frequency") is not None:
        max_population_frequency = _float(params, "max_population_frequency", 0.01)
        if not 0.0 < max_population_frequency <= 1.0:
            raise OperationError("invalid_params", "max_population_frequency must be in (0, 1]")

    include_local_context = _bool(params, "include_local_context", True)
    sort_by = _str(params, "sort_by", "phred")
    if sort_by not in effect_prediction.SORT_OPTIONS:
        raise OperationError(
            "invalid_params",
            f"sort_by must be one of {', '.join(effect_prediction.SORT_OPTIONS)}",
        )

    limit = _int(params, "limit", effect_prediction.DEFAULT_LIMIT)
    if not 1 <= limit <= effect_prediction.MAX_LIMIT:
        raise OperationError("invalid_params", f"limit must be between 1 and {effect_prediction.MAX_LIMIT}")
    cursor = _optional_str(params, "cursor")

    reader = open_agi(
        need=ActiveGenomeIndexNeed.VARIANT,
        action="querying materialized personal variant effect predictions",
        params=params,
    )
    reader.ensure_ready()
    agi_record = approved_agi_record(params, reader)
    agi_work_dir = _require_agi_work_dir(
        agi_record,
        action="querying materialized personal variant effect predictions",
    )
    matches_candidate = Path(str(agi_record["matches"])) if agi_record.get("matches") else agi_work_dir / CLINVAR_MATCHES_NAME
    clinvar_matches_path = matches_candidate if matches_candidate.is_file() else agi_work_dir / CLINVAR_MATCHES_NAME
    db_candidate = Path(str(agi_record["evidence_db"])) if agi_record.get("evidence_db") else agi_work_dir / EVIDENCE_DB_NAME
    evidence_db = db_candidate if db_candidate.is_file() else agi_work_dir / EVIDENCE_DB_NAME
    try:
        result = effect_prediction.query_effect_predictions(
            reader,
            agi_work_dir=agi_work_dir,
            clinvar_matches_path=clinvar_matches_path,
            evidence_db=evidence_db,
            model=model,
            min_phred=min_phred,
            min_raw_score=min_raw_score,
            pass_only=pass_only,
            include_unreported_quality=include_unreported_quality,
            chrom=chrom,
            region=region,
            genes=genes,
            gene_flank_bp=gene_flank_bp,
            max_gene_loeuf=max_gene_loeuf,
            regulatory_only=regulatory_only,
            clinvar_filter=clinvar_filter,
            max_population_frequency=max_population_frequency,
            include_local_context=include_local_context,
            sort_by=sort_by,
            limit=limit,
            cursor=cursor,
        )
        return _bind_actions(result, agi_record["agi_id"])
    except effect_prediction.InvalidPredictionCursor as exc:
        raise OperationError(
            "invalid_params",
            str(exc),
            details={"next_actions": [{
                "action": "restart_prediction_query", "operation": effect_prediction.QUERY_OPERATION,
                "params": {"agi_id": agi_record["agi_id"]},
            }]},
        ) from exc
    except ValueError as exc:
        raise OperationError("invalid_params", str(exc)) from exc


def _bind_actions(result: JsonObject, agi_id: str) -> JsonObject:
    """A later selection cannot change the target of an offered personal operation."""
    personal = {
        effect_prediction.MATERIALIZE_OPERATION, effect_prediction.QUERY_OPERATION,
        "variant.gather_allele_context", "evidence_updates.record_finding_snapshot", "clinvar.match_variants",
    }
    for action in result.get("evidence_envelope", {}).get("next_actions", []):
        if action.get("operation") in personal:
            action.setdefault("params", {})["agi_id"] = agi_id
    return result


def _require_agi_work_dir(agi_record: JsonObject, *, action: str) -> Path:
    work_dir = agi_record.get("work_dir")
    if not work_dir:
        raise OperationError(
            "missing_context",
            f"The selected Active Genome Index has no work directory; re-run genomi.parse_source before {action}.",
        )
    return Path(str(work_dir))


def _optional_string_list(params: JsonObject, key: str, *, max_items: int) -> list[str] | None:
    raw = params.get(key)
    if raw is None:
        return None
    if not isinstance(raw, list) or not 1 <= len(raw) <= max_items:
        raise OperationError("invalid_params", f"{key} must be an array of 1 to {max_items} strings")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise OperationError("invalid_params", f"{key} entries must be non-empty strings")
        out.append(item.strip())
    return out


def _optional_gene_list(params: JsonObject) -> list[str] | None:
    raw = params.get("genes")
    if raw is None:
        return None
    if not isinstance(raw, list) or not 1 <= len(raw) <= effect_prediction.MAX_GENES:
        raise OperationError(
            "invalid_params",
            f"genes must be an array of 1 to {effect_prediction.MAX_GENES} candidate gene symbols",
        )
    genes: list[str] = []
    seen: set[str] = set()
    for value in raw:
        if not isinstance(value, str):
            raise OperationError("invalid_params", "genes must contain strings")
        symbol = value.strip().upper()
        if not symbol or len(symbol) > 64:
            raise OperationError("invalid_params", "each gene symbol must contain 1 to 64 characters")
        if symbol not in seen:
            seen.add(symbol)
            genes.append(symbol)
    return genes
