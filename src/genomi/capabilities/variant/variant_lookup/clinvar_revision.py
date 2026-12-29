"""Compare just the ClinVar records returned by a genome-bound variant lookup."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import zlib
from functools import cached_property

from ....coordinates import chromosome_key
from ....evidence.genes import reported_genes
from ....evidence.store.helpers import canonical_significance
from ....runtime.liftover import normalize_build
from ...clinvar.matched_records import _identifier
from ...evidence_updates.clinvar_changes import _review
from ...evidence_updates.conditions import _groups, _labels
from . import clinvar_context
from .parsing import _bounded_limit, _clean_allele, _resolve_targets
from .runs import _selected_evidence_dbs

# The receipt distinguishes a sample reading with no ClinVar source (null)
# from a verified query returning no records ([]) and a legacy receipt (no digest).
_NO_CLINVAR_READING = hashlib.sha256(b"null").hexdigest()
_UNVERIFIED = "clinvar_evidence_unverified"
_SECTIONS = ("clinvar_by_rsid", "clinvar_by_allele", "clinvar_by_locus")


def _repeatable(params: dict) -> bool:
    # Paths and multi-profile selections cannot be replayed from one approved genome.
    return isinstance(params, dict) and not (
        params.get("db") or params.get("shared_db") or params.get("include_known_active_genome_indexes")
        or (params.get("include_active_genome_index") is False and not params.get("agi_id"))
    )


def _term(value: str) -> str:
    return value.strip().replace("_", " ").casefold()


def _terms(value: str | None) -> tuple[str, ...]:
    return tuple(sorted(_term(part) for part in (value or "").split("|") if part.strip()))


def _conditions(row: dict) -> tuple:
    labels = [_term(label) for label in _labels(row)]
    groups = [tuple(sorted(_identifier(value) for value in group)) for group in _groups(row)]
    # Pair concepts only when the source aligned them, preserving empty slots.
    if len(labels) == len(groups):
        return tuple(sorted(zip(labels, groups, strict=True))), ()
    return tuple((label, ()) for label in sorted(labels)), tuple(sorted(groups))


def _facts(row: dict) -> tuple:
    # Keep each assertion with its allele and identifiers. Release labels, store
    # names and import times are independent of the reported evidence.
    genes = {(gene.normalized_symbol, gene.normalized_id) for gene in reported_genes(row.get("gene_info"))}
    return (
        normalize_build(row["genome_build"]), chromosome_key(row["chrom"]), int(row["pos"]),
        _clean_allele(row["ref"]), _clean_allele(row["alt"]), str(row.get("rsid") or "").lower(),
        str(row.get("clinvar_id") or ""), str(row.get("allele_id") or ""),
        _terms(canonical_significance(row.get("clinical_significance"))), _terms(_review(row)),
        _conditions(row), tuple(sorted(genes)), str(row.get("hgvs") or "").strip(),
    )


def _digest(context: dict) -> str | None:
    try:
        rows = {_facts(row) for section in _SECTIONS for row in context.get(section, [])}
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    if not rows and not context.get("clinvar_verified_release"):
        return None
    return hashlib.sha256(json.dumps(sorted(rows), separators=(",", ":")).encode()).hexdigest()


def reading_digest(params: dict, result: dict) -> str | None:
    """Record the actual response, even if the installed release has changed since the lookup."""
    if not isinstance(result, dict) or not _repeatable(params):
        return None
    if result.get("status") not in (None, "completed") or result.get("genome_not_read"):
        return None
    personal = (result.get("evidence_envelope") or {}).get("personal_context") or {}
    context = result.get("public_context") or {}
    if not personal.get("uses_personal_dna") or context.get("clinvar_release_gap"):
        return None
    if "evidence_store_query_failed:public_context_incomplete" in (result.get("warnings") or []):
        return None
    return _digest(context)


def receipt_digest(params: dict, result: dict) -> str | None:
    """A completed personal lookup can carry sample evidence without a ClinVar reading."""
    context = result.get("public_context") or {}
    if context.get("clinvar_release_gap") or any(
        warning in {
            "clinvar_empty_lookup_unverified:check_library_and_index",
            "evidence_store_query_failed:public_context_incomplete",
        } for warning in result.get("warnings") or []
    ):
        return None
    if not context.get("clinvar_verified_release") and not any(context.get(name) for name in _SECTIONS):
        return _NO_CLINVAR_READING
    return reading_digest(params, result)


class ClinVarRecheck:
    """One journal read can compare several links against the same selected local release."""

    def __init__(self, agi: dict):
        self.agi = agi

    @cached_property
    def _store(self) -> dict | None:
        stores = _selected_evidence_dbs(db=None, shared_db=None, runs=[self.agi])
        selected, _ = clinvar_context.select_store(
            stores, normalize_build(self.agi["genome_build"]), require_current=True,
        )
        return selected

    def check(self, params: dict, digest: str | None) -> str | None:
        if digest == _NO_CLINVAR_READING:
            return None
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            return _UNVERIFIED
        if not _repeatable(params) or params.get("agi_id") not in (None, self.agi.get("agi_id")):
            return _UNVERIFIED
        try:
            build = normalize_build(self.agi["genome_build"])
            requested = params.get("genome_build") or "auto"
            if requested.lower() != "auto" and normalize_build(requested) != build:
                return _UNVERIFIED
            # Reparse only the original query. Inferred rsID targets are for
            # sample context and would pick up unrelated alleles at the locus.
            warnings: list[str] = []
            targets = _resolve_targets(
                **{key: params.get(key) for key in ("query", "rsid", "region", "chrom", "pos", "ref", "alt")},
                genome_build=build, warnings=warnings,
            )
            if warnings or not self._store:
                return _UNVERIFIED
            context = clinvar_context.query_targets(
                targets, self._store, genome_build=build, limit=_bounded_limit(params.get("limit")), warnings=warnings,
            )
            current = _digest(context) if context.get("clinvar_verified_release") else None
        except (OSError, sqlite3.Error, zlib.error, KeyError, AttributeError, TypeError, ValueError, OverflowError):
            return _UNVERIFIED
        if warnings or not current:
            return _UNVERIFIED
        return "clinvar_evidence_changed" if current != digest else None
