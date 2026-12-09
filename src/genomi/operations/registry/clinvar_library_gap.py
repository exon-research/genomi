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


def missing_clinvar_library(genome_build: str) -> JsonObject | None:
    """The uninstalled ClinVar library for ``genome_build``, or None when installed."""

    library = "clinvar-grch37" if genome_build == "GRCh37" else "clinvar-grch38"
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
