"""Session-scoped storage and integrity operations. Keep local paths private."""

from __future__ import annotations

import re
import sqlite3

from ...active_genome_index.revisions import ActiveGenomeIndexArtifactIntegrityError
from ...runtime.context import agi_preservation
from ...active_genome_index._agi_readiness import (
    ActiveGenomeIndexNeedsMigration, ActiveGenomeIndexNeedsReparse, ActiveGenomeIndexSchemaTooNew,
)
from .errors import JsonObject, OperationError


def preservation_error(exc):
    if isinstance(exc, ActiveGenomeIndexArtifactIntegrityError):
        reason = "agi_integrity_failed"
    elif isinstance(exc, ValueError) and re.fullmatch("[a-z][a-z0-9_]{1,95}", str(exc)):
        reason = str(exc)
    else:
        reason = "agi_preservation_unavailable"
    details = {"reason": reason}
    if isinstance(exc, agi_preservation.ArchiveVerificationError):
        details.update(analysis_snapshot="verified", original_bytes="failed")
    return OperationError("agi_preservation_failed", "The AGI storage operation failed.", details=details)


def _perform(action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except (ActiveGenomeIndexNeedsMigration, ActiveGenomeIndexNeedsReparse, ActiveGenomeIndexSchemaTooNew):
        raise
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, OverflowError, sqlite3.Error) as exc:
        raise preservation_error(exc) from None


def _confirm(params):
    if params.get("confirmed_by_user") is not True:
        raise OperationError("confirmation_required", "This storage operation requires explicit user confirmation.")


def _agi_archive_originals(params: JsonObject) -> JsonObject:
    _confirm(params)
    sources = params.get("sources")
    if sources != "registered_originals" and (
        not isinstance(sources, list) or not sources or not all(isinstance(p, str) and p.strip() for p in sources)
    ):
        raise OperationError("invalid_params", "Provide the complete list of confirmed original paths.")
    return _perform(agi_preservation.archive_originals, params.get("agi_snapshot_id"), sources)


def _agi_extract_originals(params: JsonObject) -> JsonObject:
    _confirm(params)
    if not isinstance(params.get("destination"), str) or not params["destination"].strip():
        raise OperationError("invalid_params", "Provide a new destination directory.")
    return _perform(agi_preservation.extract_originals, params.get("agi_snapshot_id"), params["destination"])


def _agi_verify_integrity(params: JsonObject) -> JsonObject:
    return _perform(agi_preservation.verify_integrity, params.get("agi_snapshot_id"))


def _agi_collect_archive(params: JsonObject) -> JsonObject:
    _confirm(params)
    return _perform(agi_preservation.collect_archive, dry_run=params.get("dry_run", True))


def _agi_inspect_reads(params: JsonObject) -> JsonObject:
    from ...evidence import envelope as env
    result = _perform(agi_preservation.inspect_reads, params.get("agi_snapshot_id"), params.get("member"),
                      params.get("region"), params.get("limit", 50), params.get("reference_fasta"))
    if result.get("scope") in ("retained_target_anchors", "exceptional_read_starts"):
        exceptional = result["scope"] == "exceptional_read_starts"
        fields = {
            "operation": "active_genome_index.inspect_reads",
            "personal_context": env._personal_context(uses_personal_dna=True, source="active_genome_index"),
            "query_scope": {"region": params["region"], "member": params["member"], "scope": result["scope"]},
            "coverage": {"consulted_sources": ["agi_genome_examples" if exceptional else "agi_read_panels"], "coverage_state": result["coverage_state"]},
            "observations": ({"example_count": len(result["examples"])} if exceptional else
                             {"retained_pairs": result["retained_pairs"]}),
            "guidance": ["targeted_read_support_only:do_not_infer_genotype_or_variant_absence"],
        }
        if not exceptional and ("repeat" in result["panel"] or "short_repeats" in result["panel"]):
            fields["guidance"].append("fully_spanning_repeats_only:do_not_exclude_expansions")
        if "repeat_review" in result:
            fields["coverage"]["consulted_sources"].append("agi_genome_tracks")
            fields["observations"]["repeat_review_state"] = result["repeat_review"]["state"]
        if result["coverage_state"] == "out_of_scope_for_input":
            envelope = env.not_assessed(reason="outside_retained_read_scope", **fields)
        elif result["coverage_state"] == "in_scope_empty":
            envelope = env.empty_consulted_scope(**fields)
        else:
            envelope = env.evidence_present(answer_readiness=env.SCOPED_ANSWER_ONLY, **fields)
        result["evidence_envelope"] = envelope
    return result


def _agi_reanalyze(params: JsonObject) -> JsonObject:
    from ...runtime.context.agi_reanalysis import reanalyze
    _confirm(params)
    return _perform(reanalyze, params.get("agi_snapshot_id"), params.get("reference_fasta"))
