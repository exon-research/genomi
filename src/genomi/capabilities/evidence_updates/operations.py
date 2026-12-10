"""Record what a genome's source-dependent findings read today, and what changed since."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...evidence import envelope as _env
from ...runtime.libraries import manager as library_manager
from ..clinvar.carried_classifications import read_carried_classifications
from . import clinvar_changes, snapshot_store

JsonObject = dict[str, Any]

CAPABILITY_ID = "evidence-updates"
RECORD_OPERATION = "evidence_updates.record_finding_snapshot"
COMPARE_OPERATION = "evidence_updates.compare_finding_snapshot"

CLINVAR_SOURCE = "clinvar"
TRACKED_SOURCES = (CLINVAR_SOURCE,)
# Finding families whose source states no release a later reading could be compared against.
UNTRACKED_SOURCES = (
    {"source": "pharmacogenomic_guidelines", "reason": "source_read_live_without_a_pinned_release"},
    {"source": "health_markers", "reason": "curated_catalog_carries_no_version"},
)
DEFAULT_CHANGE_LIMIT = 25

SNAPSHOT_RECORDED = "snapshot_recorded"
SNAPSHOT_ALREADY_RECORDED = "snapshot_already_recorded"
NO_EARLIER_SNAPSHOT = "no_earlier_snapshot"
LIBRARY_UNCHANGED = "library_unchanged_since_snapshot"
CHANGES_FOUND = "changes_found"
NO_CHANGES_FOUND = "no_changes_found"

_SNAPSHOT_FACTS = (
    "finding_snapshot_id",
    "library",
    "library_version",
    "library_retrieved_at",
    "recorded_at",
    "finding_count",
)


def record_finding_snapshot(
    reader: ActiveGenomeIndexReader,
    *,
    source: str,
    store: Path,
    agi_snapshot_id: str | None,
    evidence_db: Path,
    matches: Path,
    genome_build: str,
) -> JsonObject:
    """Store today's reading of ``source`` for this genome as the baseline for later comparison.

    A reading of the same library version and the same Active Genome Index
    revision as the latest snapshot is reported as already recorded.
    """

    context = _CallContext(RECORD_OPERATION, source)
    refused = _refuse_untracked_source(context)
    if refused:
        return refused
    reading = _current_reading(
        reader, context, evidence_db=evidence_db, matches=matches, genome_build=genome_build
    )
    if "classifications" not in reading:
        return reading
    classifications = reading["classifications"]
    snapshots = snapshot_store.list_snapshots(store, source)
    latest = snapshots[0] if snapshots else None
    if latest and _same_reading(latest, reading, agi_snapshot_id):
        snapshot, snapshot_state = latest, SNAPSHOT_ALREADY_RECORDED
    else:
        snapshot = snapshot_store.record_snapshot(
            store,
            source=source,
            library=reading["library"],
            library_version=reading["library_version"],
            library_retrieved_at=reading.get("library_retrieved_at"),
            agi_snapshot_id=agi_snapshot_id,
            findings=classifications,
        )
        snapshot_state = SNAPSHOT_RECORDED
    result = context.result(
        status="completed",
        coverage_state="data_returned" if classifications else "in_scope_empty",
        snapshot_state=snapshot_state,
        finding_snapshot=_snapshot_facts(snapshot),
        finding_counts_by_evidence_group=clinvar_changes.classification_group_counts(classifications),
    )
    envelope_fields = context.envelope_fields(
        reading,
        observations={"snapshot_state": snapshot_state, "finding_count": len(classifications)},
        next_actions=[_refresh_action(reading["library"]), _compare_action(source)],
    )
    if classifications:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.SCOPED_ANSWER_ONLY,
            guidance=["finding_snapshot_recorded:compare_after_next_library_refresh"],
            **envelope_fields,
        )
    else:
        result["evidence_envelope"] = _env.empty_consulted_scope(
            guidance=["empty_finding_snapshot_recorded:compare_after_next_library_refresh"],
            **envelope_fields,
        )
    return result


def compare_finding_snapshot(
    reader: ActiveGenomeIndexReader,
    *,
    source: str,
    store: Path,
    agi_snapshot_id: str | None,
    evidence_db: Path,
    matches: Path,
    genome_build: str,
    finding_snapshot_id: str | None = None,
    limit: int = DEFAULT_CHANGE_LIMIT,
) -> JsonObject:
    """Report what differs between today's reading of ``source`` and a recorded snapshot.

    The latest snapshot is compared unless ``finding_snapshot_id`` names another.
    """

    context = _CallContext(COMPARE_OPERATION, source, finding_snapshot_id=finding_snapshot_id)
    refused = _refuse_untracked_source(context)
    if refused:
        return refused
    snapshots = snapshot_store.list_snapshots(store, source)
    earlier = _select_snapshot(snapshots, finding_snapshot_id)
    reading = _current_reading(
        reader, context, evidence_db=evidence_db, matches=matches, genome_build=genome_build
    )
    if "classifications" not in reading:
        return reading
    classifications = reading["classifications"]
    current_reading = {
        key: reading[key] for key in ("library", "library_version", "library_retrieved_at") if key in reading
    } | {"finding_count": len(classifications)}

    if earlier is None:
        result = context.result(
            status="completed",
            comparison_state=NO_EARLIER_SNAPSHOT,
            current_reading=current_reading,
        )
        result["evidence_envelope"] = _env.not_assessed(
            reason="no finding snapshot has been recorded for this genome and source",
            guidance=["no_earlier_snapshot:record_finding_snapshot_before_refreshing_library"],
            **context.envelope_fields(
                reading,
                observations={"comparison_state": NO_EARLIER_SNAPSHOT},
                next_actions=[_record_action(source)],
            ),
        )
        return result

    other_snapshots = [
        _snapshot_facts(snapshot)
        for snapshot in snapshots
        if snapshot["finding_snapshot_id"] != earlier["finding_snapshot_id"]
    ]
    shared = {
        "earlier_snapshot": _snapshot_facts(earlier),
        "current_reading": current_reading,
        "other_finding_snapshots": other_snapshots,
    }
    if _same_reading(earlier, reading, agi_snapshot_id):
        result = context.result(
            status="completed",
            comparison_state=LIBRARY_UNCHANGED,
            **shared,
        )
        result["evidence_envelope"] = _env.not_assessed(
            reason="the installed library is the same version the snapshot was read from",
            guidance=["library_unchanged_since_snapshot:ask_user_to_refresh_library_before_comparing"],
            **context.envelope_fields(
                reading,
                observations={"comparison_state": LIBRARY_UNCHANGED},
                next_actions=[
                    _refresh_action(reading["library"]),
                    *_compare_older_version_actions(source, reading, other_snapshots),
                ],
            ),
        )
        return result

    comparison = clinvar_changes.compare_classifications(
        snapshot_store.snapshot_findings(store, earlier["finding_snapshot_id"]),
        classifications,
        limit=limit,
    )
    counts = comparison["change_counts"]
    changed = sum(counts[kind] for kind in clinvar_changes.CHANGE_KINDS)
    agi_changed = earlier.get("agi_snapshot_id") != agi_snapshot_id
    comparison_state = CHANGES_FOUND if changed else NO_CHANGES_FOUND
    result = context.result(
        status="completed",
        coverage_state="data_returned" if changed else "in_scope_empty",
        comparison_state=comparison_state,
        **shared,
        active_genome_index_changed_since_snapshot=agi_changed,
        compared_fields=list(clinvar_changes.COMPARED_FIELDS),
        **comparison,
    )
    envelope_fields = context.envelope_fields(
        reading,
        observations={
            "comparison_state": comparison_state,
            "changed_finding_count": changed,
            "pathogenic_classification_change_count": comparison["pathogenic_classification_change_count"],
            "active_genome_index_changed_since_snapshot": agi_changed,
        },
        next_actions=[_record_action(source)] if changed else [],
    )
    guidance = []
    if agi_changed:
        guidance.append("active_genome_index_changed_since_snapshot:do_not_attribute_changes_to_library_alone")
    if comparison["truncated_change_lists"]:
        guidance.append("change_list_stopped_at_limit:report_counts_or_raise_limit")
    if changed:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.SCOPED_ANSWER_ONLY,
            guidance=["classification_changes_found:report_from_and_to_with_review_status", *guidance],
            **envelope_fields,
        )
    else:
        result["evidence_envelope"] = _env.empty_consulted_scope(
            requires_for_true_negative=(_env.REQ_LIBRARY_COVERAGE, _env.REQ_SCOPE_ALIGNMENT),
            guidance=["no_changes_found:state_both_library_versions_compared", *guidance],
            **envelope_fields,
        )
    return result


class _CallContext:
    """The facts every result of one call repeats: which source, and what is and is not tracked."""

    def __init__(self, operation: str, source: str, *, finding_snapshot_id: str | None = None) -> None:
        self.operation = operation
        self.source = source
        self.query_scope: JsonObject = {"source": source}
        if finding_snapshot_id:
            self.query_scope["finding_snapshot_id"] = finding_snapshot_id
        self.personal_context = _env._personal_context(uses_personal_dna=True, source="active_genome_index")

    def result(self, **fields: Any) -> JsonObject:
        result: JsonObject = {"capability": CAPABILITY_ID, "source": self.source}
        result.update({key: value for key, value in fields.items() if value not in (None, [], {})})
        result["tracked_sources"] = list(TRACKED_SOURCES)
        result["untracked_sources"] = [dict(entry) for entry in UNTRACKED_SOURCES]
        return result

    def envelope_fields(
        self, reading: JsonObject, *, observations: JsonObject, next_actions: list[JsonObject]
    ) -> JsonObject:
        return {
            "operation": self.operation,
            "query_scope": self.query_scope,
            "personal_context": self.personal_context,
            "coverage": _env._coverage(
                libraries=[{"library": reading["library"], "state": "installed"}],
                consulted_sources=[self.source, "active_genome_index"],
            ),
            "observations": observations,
            "next_actions": next_actions,
        }


def _refuse_untracked_source(context: _CallContext) -> JsonObject | None:
    if context.source in TRACKED_SOURCES:
        return None
    result = context.result(status="out_of_scope_for_input", coverage_state="out_of_scope_for_input")
    result["evidence_envelope"] = _env.not_assessed(
        operation=context.operation,
        reason="source names a finding family that is not tracked across library versions",
        query_scope=context.query_scope,
        personal_context=context.personal_context,
        observations={"status": "out_of_scope_for_input"},
        guidance=["out_of_scope_for_input:use_tracked_sources"],
    )
    return result


def _current_reading(
    reader: ActiveGenomeIndexReader,
    context: _CallContext,
    *,
    evidence_db: Path,
    matches: Path,
    genome_build: str,
) -> JsonObject:
    """Today's reading, or the finished result that says why there is none."""

    reading = read_carried_classifications(
        reader,
        evidence_db=evidence_db,
        matches=matches,
        genome_build=genome_build,
        operation=context.operation,
        intent="tracking ClinVar classification changes for this Active Genome Index",
    )
    if reading.get("status") == "requires_library_install":
        library = reading["missing_library"]
        result = context.result(
            status="requires_library_install",
            missing_library=library,
            how_it_helps=reading.get("how_it_helps"),
            ask_user=reading.get("ask_user"),
        )
        result["evidence_envelope"] = _env.missing_library(
            operation=context.operation,
            library=library["library"],
            library_status_payload=library,
            query_scope=context.query_scope,
            personal_context=context.personal_context,
            intent=reading.get("intent"),
            guidance=["blocked_missing_library:ask_user_to_install"],
        )
        return result
    if not reading.get("library_version"):
        result = context.result(status="library_version_unavailable", library=reading["library"])
        result["evidence_envelope"] = _env.not_assessed(
            reason="the installed library states no release, so a reading of it cannot be told from a later one",
            guidance=["library_version_unavailable:ask_user_to_refresh_library"],
            **context.envelope_fields(
                reading,
                observations={"status": "library_version_unavailable"},
                next_actions=[_refresh_action(reading["library"])],
            ),
        )
        return result
    return reading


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


def _same_reading(snapshot: JsonObject, reading: JsonObject, agi_snapshot_id: str | None) -> bool:
    return (
        snapshot["library"] == reading["library"]
        and snapshot["library_version"] == reading["library_version"]
        and snapshot.get("agi_snapshot_id") == agi_snapshot_id
    )


def _snapshot_facts(snapshot: JsonObject) -> JsonObject:
    return {key: snapshot[key] for key in _SNAPSHOT_FACTS if snapshot.get(key) is not None}


def _refresh_action(library: str) -> JsonObject:
    return {
        "action": "refresh_library",
        "library": library,
        "operation": "genomi.install",
        "params": {"libraries": library},
        "install_command": library_manager.install_command([library]),
    }


def _record_action(source: str) -> JsonObject:
    return {"action": "record_finding_snapshot", "operation": RECORD_OPERATION, "params": {"source": source}}


def _compare_older_version_actions(source: str, reading: JsonObject, snapshots: list[JsonObject]) -> list[JsonObject]:
    """Compare against the most recent snapshot read from a different library version, when one is recorded."""

    for snapshot in snapshots:
        if (snapshot["library"], snapshot["library_version"]) != (reading["library"], reading["library_version"]):
            return [
                {
                    "action": "compare_finding_snapshot",
                    "operation": COMPARE_OPERATION,
                    "params": {"source": source, "finding_snapshot_id": snapshot["finding_snapshot_id"]},
                }
            ]
    return []


def _compare_action(source: str) -> JsonObject:
    return {"action": "compare_finding_snapshot", "operation": COMPARE_OPERATION, "params": {"source": source}}
