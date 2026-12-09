"""Report a missing ClinVar library on results that read stored ClinVar context.

An empty ClinVar section means "no record" only when the library for that
genome build is installed. These helpers put the missing-library state into the
result's evidence envelope so the two cases cannot be confused.
"""

from __future__ import annotations

from ...evidence import envelope as _env
from ...runtime.libraries import manager as library_manager
from .errors import JsonObject

CLINVAR_LIBRARY_NOT_INSTALLED_GUIDANCE = (
    "clinvar_library_not_installed:do_not_read_empty_clinvar_context_as_no_clinvar_record"
)


def clinvar_library_for_build(genome_build: str) -> str:
    """The ClinVar library that holds records on ``genome_build``'s coordinates."""

    return "clinvar-grch37" if str(genome_build or "").strip().lower() in {"grch37", "hg19"} else "clinvar-grch38"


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

    envelope = result["evidence_envelope"]
    coverage = envelope.setdefault("coverage", {})
    coverage.setdefault("libraries", []).append({**library, "state": "missing"})
    envelope.setdefault("next_actions", []).append(
        {"action": "install_library", "library": library["library"], "install_command": library.get("install_command")}
    )
    envelope["guidance"] = [*envelope.get("guidance", []), CLINVAR_LIBRARY_NOT_INSTALLED_GUIDANCE]
    return result
