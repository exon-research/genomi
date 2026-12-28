"""Record and compare finding snapshots for materialized AlphaGenome AVI personal predictions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...active_genome_index.reader import ActiveGenomeIndexReader
from ...evidence import envelope as _env
from ...runtime.libraries import manager as library_manager
from ..variant.effect_prediction.models import ALPHAGENOME_AVI, ALPHAGENOME_AVI_LIBRARY
from ..variant.effect_prediction.personal_materialize import MATERIALIZE_OPERATION
from . import actions, prediction_changes, snapshot_store

JsonObject = dict[str, Any]


def record_prediction_snapshot(
    reader: ActiveGenomeIndexReader,
    *,
    context: Any,
    agi_id: str,
    store: Path,
    agi_work_dir: Path,
    agi_snapshot_id: str | None,
    genome_build: str,
) -> JsonObject:
    context.query_scope["genome_build"] = genome_build
    context.query_scope["phred_threshold"] = prediction_changes.DEFAULT_SNAPSHOT_PHRED_THRESHOLD

    reading = prediction_changes.read_current_avi_reading(
        reader,
        agi_work_dir=agi_work_dir,
        phred_threshold=prediction_changes.DEFAULT_SNAPSHOT_PHRED_THRESHOLD,
    )
    if blocked := _handle_unready_reading(context, reading, agi_id):
        return blocked

    alleles = reading["alleles"]
    snapshots = snapshot_store.list_snapshots(store, ALPHAGENOME_AVI)
    latest = snapshots[0] if snapshots else None

    if latest and _same_prediction_reading(store, latest, reading, agi_snapshot_id):
        snapshot, snapshot_state = latest, "snapshot_already_recorded"
    else:
        snapshot = snapshot_store.record_snapshot(
            store,
            source=ALPHAGENOME_AVI,
            library=reading["library"],
            library_version=reading["library_version"],
            library_retrieved_at=reading.get("library_retrieved_at"),
            agi_snapshot_id=agi_snapshot_id,
            findings=reading["findings"],
        )
        # Keep finding_count reflecting actual alleles (excluding internal metadata row).
        snapshot["finding_count"] = len(alleles)
        snapshot_state = "snapshot_recorded"

    snapshot_facts = _prediction_snapshot_facts(snapshot, len(alleles))
    result = context.result(
        status="completed",
        coverage_state="data_returned" if alleles else "in_scope_empty",
        snapshot_state=snapshot_state,
        finding_snapshot=snapshot_facts,
        finding_counts_by_score_tier=prediction_changes.score_tier_counts(alleles),
        score_summary=reading["meta"].get("score_summary"),
    )
    envelope_fields = context.envelope_fields(
        reading,
        observations={
            "snapshot_state": snapshot_state,
            "finding_count": len(alleles),
            "phred_threshold": prediction_changes.DEFAULT_SNAPSHOT_PHRED_THRESHOLD,
        },
        next_actions=[actions.compare(agi_id, ALPHAGENOME_AVI, snapshot["finding_snapshot_id"])],
    )
    if alleles:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.SCOPED_ANSWER_ONLY,
            guidance=[
                "finding_snapshot_recorded:compare_after_next_library_refresh",
                "computational_prediction:do_not_report_as_clinical_classification",
            ],
            **envelope_fields,
        )
    else:
        result["evidence_envelope"] = _env.empty_consulted_scope(
            guidance=["empty_finding_snapshot_recorded:compare_after_next_library_refresh"],
            **envelope_fields,
        )
    return result


def compare_prediction_snapshot(
    reader: ActiveGenomeIndexReader,
    *,
    context: Any,
    agi_id: str,
    store: Path,
    agi_work_dir: Path,
    agi_snapshot_id: str | None,
    genome_build: str,
    finding_snapshot_id: str | None = None,
    limit: int = 25,
    cursor: str | None = None,
) -> JsonObject:
    context.query_scope["genome_build"] = genome_build
    snapshots = snapshot_store.list_snapshots(store, ALPHAGENOME_AVI)
    earlier = _select_snapshot(snapshots, finding_snapshot_id)

    if cursor and not finding_snapshot_id:
        raise ValueError("A change cursor requires its finding_snapshot_id.")

    earlier_meta: JsonObject = {}
    earlier_alleles: dict[str, JsonObject] = {}
    threshold = prediction_changes.DEFAULT_SNAPSHOT_PHRED_THRESHOLD
    if earlier is not None:
        raw_prev = snapshot_store.snapshot_findings(store, earlier["finding_snapshot_id"])
        earlier_meta, earlier_alleles = prediction_changes.split_snapshot_findings(raw_prev)
        threshold = float(earlier_meta.get("phred_threshold") or threshold)

    context.query_scope["phred_threshold"] = threshold
    reading = prediction_changes.read_current_avi_reading(
        reader,
        agi_work_dir=agi_work_dir,
        phred_threshold=threshold,
    )
    if blocked := _handle_unready_reading(context, reading, agi_id):
        return blocked

    alleles = reading["alleles"]
    current_reading = {
        key: reading[key] for key in ("library", "library_version", "library_retrieved_at") if reading.get(key) is not None
    } | {"finding_count": len(alleles)}

    if earlier is None:
        result = context.result(
            status="completed",
            comparison_state="no_earlier_snapshot",
            current_reading=current_reading,
        )
        result["evidence_envelope"] = _env.not_assessed(
            reason="no_earlier_snapshot",
            guidance=["no_earlier_snapshot:record_finding_snapshot_before_refreshing_library"],
            **context.envelope_fields(
                reading,
                observations={"comparison_state": "no_earlier_snapshot"},
                next_actions=[actions.record(agi_id, ALPHAGENOME_AVI)],
            ),
        )
        return result

    other_snapshots = [
        _prediction_snapshot_facts(snapshot, max(0, int(snapshot["finding_count"]) - 1))
        for snapshot in snapshots
        if snapshot["finding_snapshot_id"] != earlier["finding_snapshot_id"]
    ]
    shared: JsonObject = {
        "earlier_snapshot": _prediction_snapshot_facts(earlier, len(earlier_alleles)),
        "current_reading": current_reading,
        "other_finding_snapshots": other_snapshots[:10],
        **({"other_snapshot_count": len(other_snapshots)} if len(other_snapshots) > 10 else {}),
    }

    if not _same_coverage(earlier_meta, reading["meta"]):
        result = context.result(status="not_assessed", comparison_state="different_prediction_scope", **shared)
        result["evidence_envelope"] = _env.not_assessed(
            reason="different_prediction_scope",
            **context.envelope_fields(
                reading,
                observations={
                    "earlier_scope": earlier_meta.get("scope", "unknown"),
                    "earlier_chromosomes": earlier_meta.get("requested_chromosomes", []),
                    "current_scope": reading["meta"]["scope"],
                    "current_chromosomes": reading["meta"]["requested_chromosomes"],
                },
                next_actions=[{
                    "action": "materialize_personal_effect_predictions",
                    "operation": MATERIALIZE_OPERATION,
                    "params": {"model": ALPHAGENOME_AVI, "agi_id": agi_id, "force": True,
                               **({"chromosomes": earlier_meta["requested_chromosomes"]}
                                  if earlier_meta.get("requested_chromosomes") else {})},
                }] if earlier_meta.get("scope") else [actions.record(agi_id, ALPHAGENOME_AVI)],
            ),
        )
        return result

    if _same_prediction_reading(store, earlier, reading, agi_snapshot_id, earlier_meta=earlier_meta):
        if cursor:
            raise ValueError("The change cursor does not match the installed release.")
        result = context.result(
            status="completed",
            comparison_state="library_unchanged_since_snapshot",
            **shared,
        )
        result["evidence_envelope"] = _env.not_assessed(
            reason="library_unchanged_since_snapshot",
            guidance=["library_unchanged_since_snapshot:rematerialize_after_updating_prediction_library"],
            **context.envelope_fields(
                reading,
                observations={"comparison_state": "library_unchanged_since_snapshot"},
                next_actions=[
                    {
                        "action": "materialize_personal_effect_predictions",
                        "operation": MATERIALIZE_OPERATION,
                        "params": {"model": ALPHAGENOME_AVI, "agi_id": agi_id,
                                   **({"chromosomes": earlier_meta["requested_chromosomes"]}
                                      if earlier_meta.get("requested_chromosomes") else {})},
                    }
                ],
            ),
        )
        return result

    snapshot_id = earlier["finding_snapshot_id"]
    offset, next_cursor = (
        prediction_changes.prediction_page_position(
            cursor,
            snapshot_id=snapshot_id,
            agi_snapshot_id=agi_snapshot_id,
            reading=reading,
            limit=limit,
        )
        if cursor
        else (0, None)
    )
    comparison = prediction_changes.compare_prediction_readings(
        reader,
        earlier_meta=earlier_meta,
        earlier_alleles=earlier_alleles,
        current_reading=reading,
        limit=limit,
        offset=offset,
    )
    counts = comparison["change_counts"]
    changed = sum(counts[kind] for kind in prediction_changes.PREDICTION_CHANGE_KINDS)
    next_actions: list[JsonObject] = []
    if comparison["truncated_change_lists"]:
        page_cursor = next_cursor or prediction_changes.prediction_page_position(
            None,
            snapshot_id=snapshot_id,
            agi_snapshot_id=agi_snapshot_id,
            reading=reading,
            limit=limit,
        )[1]
        next_actions.append(actions.compare(
            agi_id, ALPHAGENOME_AVI, snapshot_id, limit=limit, cursor=page_cursor,
        ))
    elif changed:
        next_actions.append(actions.record(agi_id, ALPHAGENOME_AVI))

    agi_changed = earlier.get("agi_snapshot_id") != agi_snapshot_id
    global_shifted = bool((comparison.get("calibration_summary") or {}).get("global_distribution_shifted"))
    comparison_state = "changes_found" if changed else "no_changes_found"
    result = context.result(
        status="completed",
        coverage_state="data_returned" if changed else "in_scope_empty",
        comparison_state=comparison_state,
        **shared,
        active_genome_index_changed_since_snapshot=agi_changed,
        compared_fields=list(prediction_changes.COMPARED_PREDICTION_FIELDS),
        **comparison,
    )
    envelope_fields = context.envelope_fields(
        reading,
        observations={
            "comparison_state": comparison_state,
            "changed_finding_count": changed,
            "active_genome_index_changed_since_snapshot": agi_changed,
            "global_distribution_shifted": global_shifted,
        },
        next_actions=next_actions,
    )
    guidance: list[str] = [
        "computational_prediction:do_not_report_as_clinical_classification",
        "prediction_score_is_genome_wide_rank:do_not_interpret_phred_as_disease_probability",
    ]
    if agi_changed:
        guidance.append("active_genome_index_changed_since_snapshot:do_not_attribute_changes_to_library_alone")
    if global_shifted:
        guidance.append("prediction_calibration_shifted:distinguish_global_rank_shift_from_variant_reassessment")
    if comparison["truncated_change_lists"]:
        guidance.append("change_list_stopped_at_limit:read_next_change_page")

    if changed:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.SCOPED_ANSWER_ONLY,
            guidance=["finding_changes_found:report_each_change_kind_with_its_evidence", *guidance],
            **envelope_fields,
        )
    else:
        result["evidence_envelope"] = _env.empty_consulted_scope(
            requires_for_true_negative=(_env.REQ_LIBRARY_COVERAGE, _env.REQ_SCOPE_ALIGNMENT),
            guidance=["no_changes_found:state_both_library_versions_compared", *guidance],
            **envelope_fields,
        )
    return result


def _handle_unready_reading(context: Any, reading: JsonObject, agi_id: str) -> JsonObject | None:
    if reading.get("status") == "source_unavailable":
        return context.blocked(reading, str(reading.get("reason") or "source_unavailable"))
    if reading.get("status") != "not_materialized":
        return None
    refresh_scope = reading.get("refresh_scope")
    if refresh_scope is None and not library_manager.status(ALPHAGENOME_AVI_LIBRARY).get("installed"):
        missing = library_manager.missing_request(
            ALPHAGENOME_AVI_LIBRARY,
            operation=context.operation,
            intent="tracking AlphaGenome AVI prediction changes for this Active Genome Index",
        )
        result = context.result(
            status="requires_library_install",
            missing_library=missing["missing_library"],
            how_it_helps=missing.get("how_it_helps"),
            ask_user=missing.get("ask_user"),
        )
        result["evidence_envelope"] = _env.missing_library(
            operation=context.operation,
            library=ALPHAGENOME_AVI_LIBRARY,
            library_status_payload=missing["missing_library"],
            query_scope=context.query_scope,
            personal_context=context.personal_context,
            intent=missing.get("intent"),
            guidance=["blocked_missing_library:ask_user_to_install"],
        )
        return result

    mat_status = str(reading.get("materialization_status") or "not_materialized")
    result = context.result(status=mat_status, library=ALPHAGENOME_AVI_LIBRARY)
    result["evidence_envelope"] = _env.not_assessed(
        operation=context.operation,
        reason=mat_status,
        query_scope=context.query_scope,
        personal_context=context.personal_context,
        coverage=_env._coverage(
            libraries=[{"library": ALPHAGENOME_AVI_LIBRARY, "state": "not_materialized"}],
            consulted_sources=["active_genome_index"],
        ),
        observations={"materialization_status": mat_status},
        next_actions=[
            {
                "action": "materialize_personal_effect_predictions",
                "operation": MATERIALIZE_OPERATION,
                "params": {"model": ALPHAGENOME_AVI, "agi_id": agi_id, **(refresh_scope or {})},
            }
        ],
        guidance=["personal_predictions_not_materialized:run_variant_match_effect_predictions"],
    )
    return result


def _same_coverage(earlier: JsonObject, current: JsonObject) -> bool:
    """Silence outside either panel cannot establish a lost or new prediction."""
    scope = current.get("scope")
    if not scope or earlier.get("scope") != scope or earlier.get("genome_build") != current.get("genome_build"):
        return False
    if scope == "whole_genome":
        return True
    return (scope == "partial_chromosomes" and bool(current.get("requested_chromosomes"))
            and earlier.get("requested_chromosomes") == current["requested_chromosomes"])


def _same_prediction_reading(
    store: Path,
    snapshot: JsonObject,
    reading: JsonObject,
    agi_snapshot_id: str | None,
    *,
    earlier_meta: JsonObject | None = None,
) -> bool:
    if snapshot["library"] != reading["library"]:
        return False
    if snapshot.get("agi_snapshot_id") != agi_snapshot_id:
        return False
    if snapshot["library_version"] != reading["library_version"]:
        return False
    meta = earlier_meta
    if meta is None:
        raw = snapshot_store.snapshot_findings(store, snapshot["finding_snapshot_id"])
        meta, _ = prediction_changes.split_snapshot_findings(raw)
    return _same_coverage(meta, reading["meta"]) and meta.get("source_fingerprint") == reading.get("source_fingerprint")


def _select_snapshot(snapshots: list[JsonObject], finding_snapshot_id: str | None) -> JsonObject | None:
    if not finding_snapshot_id:
        return snapshots[0] if snapshots else None
    for snapshot in snapshots:
        if snapshot["finding_snapshot_id"] == finding_snapshot_id:
            return snapshot
    recorded = ", ".join(snapshot["finding_snapshot_id"] for snapshot in snapshots) or "none"
    raise ValueError(
        f"finding_snapshot_id {finding_snapshot_id!r} is not a snapshot of this genome; recorded snapshots: {recorded}"
    )


def _prediction_snapshot_facts(snapshot: JsonObject, allele_count: int) -> JsonObject:
    facts = {
        key: snapshot[key]
        for key in (
            "finding_snapshot_id",
            "library",
            "library_version",
            "library_retrieved_at",
            "recorded_at",
        )
        if snapshot.get(key) is not None
    }
    facts["finding_count"] = allele_count
    return facts
