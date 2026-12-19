"""Record what a genome's source-dependent findings read today, and what changed since."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...evidence import envelope as _env
from ...runtime.libraries import manager as library_manager
from ..clinvar.carried_classifications import read_carried_classifications, release_date
from ..variant.effect_prediction.models import ALPHAGENOME_AVI
from . import clinvar_changes, prediction_updates, snapshot_store
from .comparison_scope import comparison_gap, page_position
from .sample_support import attach_current_support

JsonObject = dict[str, Any]

CAPABILITY_ID = "evidence-updates"
RECORD_OPERATION = "evidence_updates.record_finding_snapshot"
COMPARE_OPERATION = "evidence_updates.compare_finding_snapshot"

CLINVAR_SOURCE = "clinvar"
ALPHAGENOME_AVI_SOURCE = ALPHAGENOME_AVI
TRACKED_SOURCES = (CLINVAR_SOURCE, ALPHAGENOME_AVI_SOURCE)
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
    agi_work_dir: Path | None = None,
) -> JsonObject:
    """Store today's reading of ``source`` for this genome as the baseline for later comparison.

    A reading of the same library version and the same Active Genome Index
    revision as the latest snapshot is reported as already recorded.
    """

    context = _CallContext(RECORD_OPERATION, source)
    if source == ALPHAGENOME_AVI_SOURCE:
        return prediction_updates.record_prediction_snapshot(
            reader,
            context=context,
            store=store,
            agi_work_dir=agi_work_dir or store.parent,
            agi_snapshot_id=agi_snapshot_id,
            genome_build=genome_build,
        )
    reading = _current_reading(
        reader, context, evidence_db=evidence_db, matches=matches, genome_build=genome_build
    )
    if "classifications" not in reading:
        return reading
    classifications = reading["classifications"]
    snapshots = snapshot_store.list_snapshots(store, source)
    latest = snapshots[0] if snapshots else None
    if latest:
        previous = snapshot_store.snapshot_findings(store, latest["finding_snapshot_id"])
        if gap := comparison_gap(latest, previous, reading, agi_snapshot_id):
            return context.blocked(reading, gap, latest)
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
    cursor: str | None = None,
    agi_work_dir: Path | None = None,
) -> JsonObject:
    """Report what differs between today's reading of ``source`` and a recorded snapshot.

    The latest snapshot is compared unless ``finding_snapshot_id`` names another.
    """

    context = _CallContext(COMPARE_OPERATION, source, finding_snapshot_id=finding_snapshot_id)
    if source == ALPHAGENOME_AVI_SOURCE:
        return prediction_updates.compare_prediction_snapshot(
            reader,
            context=context,
            store=store,
            agi_work_dir=agi_work_dir or store.parent,
            agi_snapshot_id=agi_snapshot_id,
            genome_build=genome_build,
            finding_snapshot_id=finding_snapshot_id,
            limit=limit,
            cursor=cursor,
        )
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

    if cursor and not finding_snapshot_id:
        raise ValueError("A change cursor requires its finding_snapshot_id.")
    if earlier is None:
        result = context.result(
            status="completed",
            comparison_state=NO_EARLIER_SNAPSHOT,
            current_reading=current_reading,
        )
        result["evidence_envelope"] = _env.not_assessed(
            reason=NO_EARLIER_SNAPSHOT,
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
        "other_finding_snapshots": other_snapshots[:10],
        **({"other_snapshot_count": len(other_snapshots)} if len(other_snapshots) > 10 else {}),
    }
    previous = snapshot_store.snapshot_findings(store, earlier["finding_snapshot_id"])
    if gap := comparison_gap(earlier, previous, reading, agi_snapshot_id):
        return context.blocked(reading, gap, earlier)
    if _same_reading(earlier, reading, agi_snapshot_id):
        if cursor:
            raise ValueError("The change cursor does not match the installed release.")
        result = context.result(
            status="completed",
            comparison_state=LIBRARY_UNCHANGED,
            **shared,
        )
        result["evidence_envelope"] = _env.not_assessed(
            reason=LIBRARY_UNCHANGED,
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

    snapshot_id = earlier["finding_snapshot_id"]

    def position() -> tuple[int, str]:
        return page_position(cursor, snapshot_id=snapshot_id, agi_snapshot_id=agi_snapshot_id, reading=reading, limit=limit)

    # Avoid hashing a genome's classifications for the common single-page case.
    offset, next_cursor = position() if cursor else (0, None)
    comparison = clinvar_changes.compare_classifications(previous, classifications, limit=limit, offset=offset)
    attach_current_support(reader, comparison)
    counts = comparison["change_counts"]
    changed = sum(counts[kind] for kind in clinvar_changes.CHANGE_KINDS)
    next_actions = []
    if comparison["truncated_change_lists"]:
        next_actions.append({
            "action": "read_next_change_page",
            "operation": COMPARE_OPERATION,
            "params": {
                "source": source, "finding_snapshot_id": snapshot_id, "limit": limit,
                "cursor": next_cursor or position()[1],
            },
        })
    elif changed:
        next_actions.append(_record_action(source))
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
        next_actions=next_actions,
    )
    guidance = []
    if agi_changed:
        guidance.append("active_genome_index_changed_since_snapshot:do_not_attribute_changes_to_library_alone")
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


class _CallContext:
    """The facts every result of one call repeats: which source, and what is and is not tracked."""

    def __init__(self, operation: str, source: str, *, finding_snapshot_id: str | None = None) -> None:
        self.operation = operation
        self.source = source
        self.query_scope: JsonObject = {"source": source}
        if source == CLINVAR_SOURCE:
            self.query_scope["classification_scope"] = "clinvar_variation_aggregate"
        if finding_snapshot_id:
            self.query_scope["finding_snapshot_id"] = finding_snapshot_id
        self.personal_context = _env._personal_context(uses_personal_dna=True, source="active_genome_index")

    def result(self, **fields: Any) -> JsonObject:
        result: JsonObject = {"capability": CAPABILITY_ID, "source": self.source}
        result.update({key: value for key, value in fields.items() if value not in (None, [], {})})
        result["tracked_sources"] = list(TRACKED_SOURCES)
        result["untracked_sources"] = [dict(entry) for entry in UNTRACKED_SOURCES]
        return result

    def blocked(self, reading: JsonObject, reason: str, snapshot: JsonObject | None = None) -> JsonObject:
        observations = {"reason": reason, "library_version": reading["library_version"]}
        if snapshot:
            observations["snapshot_library_version"] = snapshot["library_version"]
            observations["finding_snapshot_id"] = snapshot["finding_snapshot_id"]
        return self.result(
            status="source_unavailable",
            evidence_envelope=_env.not_assessed(
                reason=reason,
                guidance=["incomparable_reading:verify_release_and_allele_identity_before_comparing"],
                **self.envelope_fields(reading, observations=observations, next_actions=[_refresh_action(reading["library"])]),
            ),
        )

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


def refuse_untracked_source(operation: str, source: str) -> JsonObject | None:
    if source in TRACKED_SOURCES:
        return None
    context = _CallContext(operation, source)
    context.personal_context = _env._personal_context()
    result = context.result(status="out_of_scope_for_input", coverage_state="out_of_scope_for_input")
    result["evidence_envelope"] = _env.not_assessed(
        operation=context.operation,
        reason="untracked_source",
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

    if refusal := refuse_untracked_source(context.operation, context.source):
        return refusal
    context.query_scope["genome_build"] = genome_build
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
    if reading.get("status") == "source_unavailable":
        return context.blocked(reading, reading["reason"])
    if not reading.get("library_version"):
        result = context.result(status="library_version_unavailable", library=reading["library"])
        result["evidence_envelope"] = _env.not_assessed(
            reason="library_version_unavailable",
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
        and release_date(snapshot["library_version"]) == release_date(reading["library_version"])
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
