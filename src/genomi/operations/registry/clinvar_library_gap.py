"""Report a missing ClinVar library on results that read stored ClinVar context.

An empty ClinVar section means "no record" only when the library for that
genome build is installed. These helpers put the missing-library state into the
result's evidence envelope so the two cases cannot be confused.
"""

from __future__ import annotations

from pathlib import Path

from ...evidence import envelope as _env
from ...evidence.store.clinvar_release import clinvar_library_for_build, installed_release, stored_release
from ...runtime.external import file_metadata, read_manifest
from ...runtime.libraries import manager as library_manager
from .agi_access import resolve_agi_record
from .errors import JsonObject


def with_clinvar_library_state(result: JsonObject, *, operation: str, genome_build: str) -> JsonObject:
    """State a missing ClinVar library on a result that gathers stored ClinVar context.

    A result holding evidence from its other sources keeps that evidence and
    gains the missing library; a result with nothing else is blocked on it.
    """

    sources = result.get("sources") or {}
    imported_build = str(sources.get("clinvar_genome_build") or "")
    if sources.get("clinvar_source") and clinvar_library_for_build(imported_build) == clinvar_library_for_build(
        genome_build
    ):
        return result
    library = missing_clinvar_library(genome_build)
    if library is None:
        return result
    envelope = _env.derive_default_envelope(operation, result)
    if envelope.get("finding_state") == "evidence_present":
        result["evidence_envelope"] = envelope
        return note_missing_clinvar_library(result, library)
    return blocked_by_missing_clinvar_library(
        result, operation=operation, query_scope=dict(result.get("query") or {}), library=library
    )


def missing_clinvar_library(genome_build: str) -> JsonObject | None:
    """The uninstalled ClinVar library for ``genome_build``, or None when installed."""

    library = clinvar_library_for_build(genome_build)
    status = library_manager.status(library)
    if status.get("installed"):
        return None
    return {
        key: value
        for key, value in {
            "library": library,
            "title": status.get("title"),
            "install_command": status.get("install_command"),
            "helps": status.get("helps"),
        }.items()
        if value
    }


def blocked_by_missing_clinvar_library(
    result: JsonObject, *, operation: str, query_scope: JsonObject, library: JsonObject
) -> JsonObject:
    """A result whose only evidence source is the ClinVar library that is not installed."""

    result["evidence_envelope"] = _env.missing_library(
        operation=operation,
        library=library["library"],
        library_status_payload=library,
        query_scope=query_scope,
        guidance=["blocked_missing_library:ask_user_to_install"],
    )
    return result


def note_missing_clinvar_library(result: JsonObject, library: JsonObject) -> JsonObject:
    """Add the missing ClinVar library to an envelope that carries other evidence."""

    _env.note_missing_library(result["evidence_envelope"], library)
    return result


def stale_context(resolved: JsonObject, *, operation: str) -> JsonObject | None:
    """Keep a prior match file or evidence database from standing in for an installed release."""
    build = str(resolved.get("genome_build") or "GRCh38")
    installed = installed_release(build)
    digest = library_manager.installed_clinvar_digest(build)
    matches = Path(resolved["matches"]) if resolved.get("matches") else None
    versions = set()
    incomplete = False
    if resolved.get("db"):
        release = stored_release(Path(resolved["db"]), build, include_linked=True)
        if release:
            versions.add(release.version)
            incomplete = release.stale(installed, digest)
    if matches and matches.is_file():
        manifest = read_manifest(f"{matches}.genomi-manifest.json")
        agi_record = resolve_agi_record(resolved, require_approved=True) or {}
        if manifest:
            evidence = manifest.get("clinvar_evidence") or {}
            versions.add(evidence.get("source_version"))
            if digest and evidence.get("source_sha256") and evidence.get("genome_build") == build:
                incomplete |= evidence["source_sha256"] != digest
            incomplete |= manifest.get("output_metadata") != file_metadata(matches)
            if agi_path := agi_record.get("agi_path"):
                incomplete |= manifest.get("input_active_genome_index") != file_metadata(agi_path)
        elif agi_record:
            incomplete = True
    stale = sorted(v for v in versions if v and installed and v != installed)
    if not stale and not incomplete:
        return None
    personal = bool(matches)
    return {
        "status": "materialization_incomplete",
        "evidence_envelope": _env.not_assessed(
            operation=operation,
            reason="stale_clinvar_evidence",
            query_scope={"genome_build": build},
            personal_context=_env._personal_context(uses_personal_dna=personal, source="active_genome_index" if personal else None),
            observations={"installed_release": installed, "stale_releases": stale, "incomplete_matches": incomplete},
            guidance=["stale_clinvar_evidence:refresh_before_reporting_classifications"],
            next_actions=[{"action": "refresh_genome_matches", "operation": "clinvar.match_variants"}] if personal else [],
        ),
    }
