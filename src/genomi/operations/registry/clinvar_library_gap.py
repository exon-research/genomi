"""Report a missing ClinVar library on results that read stored ClinVar context.

An empty ClinVar section means "no record" only when the library for that
genome build is installed. These helpers put the missing-library state into the
result's evidence envelope so the two cases cannot be confused.
"""

from __future__ import annotations

from pathlib import Path

from ...capabilities.clinvar.actions import refresh_matches_action
from ...evidence import envelope as _env
from ...evidence.store.clinvar_files import match_manifest
from ...runtime.context.agi_access import session_read_targets
from ...evidence.store.clinvar_release import clinvar_library_for_build, installed_release, stored_release
from ...evidence.store.constants import CLINVAR_MATCH_RULE_SET_VERSION
from ...evidence.store.sample_scope import SampleEvidenceScope
from ...runtime.external import file_metadata
from ...runtime.libraries import manager as library_manager
from .errors import JsonObject


def with_clinvar_library_state(
    result: JsonObject, *, operation: str, genome_build: str,
    sample_scope: SampleEvidenceScope = SampleEvidenceScope(),
) -> JsonObject:
    """State a missing ClinVar library on a result that gathers stored ClinVar context.

    A result holding evidence from its other sources keeps that evidence and
    gains the missing library; a result with nothing else is blocked on it.
    """

    sources = result.get("sources") or {}
    imported_build = str(sources.get("clinvar_genome_build") or "")
    imported = sources.get("clinvar_source") and clinvar_library_for_build(imported_build) == clinvar_library_for_build(
        genome_build
    )
    library = None if imported else missing_clinvar_library(genome_build)
    result["evidence_envelope"] = _gather_envelope(operation, result, imported=bool(imported))
    if library:
        if result["evidence_envelope"]["finding_state"] == "evidence_present":
            note_missing_clinvar_library(result, library)
        else:
            blocked_by_missing_clinvar_library(
                result, operation=operation, query_scope=dict(result.get("query") or {}), library=library
            )
    if not sample_scope.public_only:
        result["agi_snapshot_id"] = sample_scope.agi_snapshot_id
        result["evidence_envelope"]["personal_context"] = _env._personal_context(
            uses_personal_dna=True, source="active_genome_index",
        )
    return result


def _gather_envelope(operation: str, result: JsonObject, *, imported: bool) -> JsonObject:
    """Account for allele evidence nested by source, as for the gene-level result."""
    curated = (result.get("curated_evidence") or {}).get("clinvar")
    if not curated:
        return _env.derive_default_envelope(operation, result)
    # Project just the relevant sources into the common count reader.
    # A database-wide QC result alone cannot establish an allele observation.
    sample = result.get("private_sample_context") or {}
    sources = {k: sample[k] for k in ("genotype_support", "region_callability") if k in sample}
    envelope = _env.derive_default_envelope(operation, {**result, "clinvar": curated, **sources})
    if imported:
        if envelope["finding_state"] == "not_assessed":
            envelope = _env.empty_consulted_scope(
                operation=operation, query_scope=result["query"], observations={"clinvar.count": 0},
            )
        envelope["coverage"]["consulted_sources"].append("clinvar")
    latest = (sample.get("genotype_support") or {}).get("latest")
    if latest and latest.get("support_status") != "supported":
        envelope["observations"]["support_status"] = latest.get("support_status")
        envelope["guidance"].append("genotype_support_insufficient:withhold_personal_allele_claim")
    return envelope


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


def stale_context(
    resolved: JsonObject, *, operation: str, sample_scope: SampleEvidenceScope,
) -> JsonObject | None:
    """Require matches from the verified snapshot and the installed ClinVar release."""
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
        try:
            manifest = match_manifest(matches)
        except (OSError, ValueError):
            manifest = {}
        if (
            sample_scope.public_only
            or manifest.get("rule_set_version") != CLINVAR_MATCH_RULE_SET_VERSION
            or manifest.get("sample_input_id") != sample_scope.agi_snapshot_id
            or manifest.get("input_active_genome_index") != file_metadata(sample_scope.agi_path)
            or manifest.get("genome_build") != build
            or not isinstance(manifest.get("clinvar_evidence"), dict)
        ):
            incomplete = True
        else:
            evidence = manifest["clinvar_evidence"]
            # A lifted match uses the release on the library assembly. A
            # missing digest must not silently disable an available check.
            cache_build = manifest.get("cache_genome_build")
            source_version = evidence.get("source_version")
            if (
                cache_build not in ("GRCh37", "GRCh38")
                or evidence.get("genome_build") != cache_build
                or (source_version is not None and not isinstance(source_version, str))
            ):
                incomplete = True
            else:
                expected = installed if cache_build == build else installed_release(cache_build)
                required_digest = digest if cache_build == build else library_manager.installed_clinvar_digest(cache_build)
                if expected and source_version != expected:
                    incomplete = True
                if required_digest and evidence.get("source_sha256") != required_digest:
                    incomplete = True
                if cache_build == build:
                    versions.add(source_version)
    stale = sorted(v for v in versions if v and installed and v != installed)
    if not stale and not incomplete:
        return None
    personal = not sample_scope.public_only
    return {
        "status": "materialization_incomplete",
        "evidence_envelope": _env.not_assessed(
            operation=operation,
            reason="stale_clinvar_evidence",
            query_scope={"genome_build": build},
            personal_context=_env._personal_context(uses_personal_dna=personal, source="active_genome_index" if personal else None),
            observations={"installed_release": installed, "stale_releases": stale, "incomplete_matches": incomplete},
            guidance=["stale_clinvar_evidence:refresh_before_reporting_classifications"],
            next_actions=(
                [refresh_matches_action(
                    agi_id=sample_scope.agi_id, genome_build=build, requires_db=not sample_scope.approved_store,
                )]
                if personal and sample_scope.agi_id and not session_read_targets() else []
            ),
        ),
    }
