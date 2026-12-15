"""One reading of the ClinVar classifications of the variants a genome carries.

A reading names the ClinVar library and release it was read from, so two
readings taken against different releases can be compared record by record.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...evidence.store.candidate_scoring import _candidate_evidence_groups
from ...evidence.store.constants import CONFLICTING_CLINSIG
from ...evidence.store.helpers import _gene_symbols, _iter_jsonl
from ...runtime.libraries import manager as library_manager
from ..variant.variant_lookup.parsing import _clean_chrom
from . import static_annotation
from .static_annotation.cache import library_name_for_clinvar

JsonObject = dict[str, Any]

# ClinVar renamed this term in 2024; both labels state the same classification.
_RENAMED_SIGNIFICANCE = {"Conflicting_interpretations_of_pathogenicity": CONFLICTING_CLINSIG}


def release_date(value: str | None) -> date | None:
    if not isinstance(value, str):
        return None
    if len(value) == 8 and value.isdecimal():
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def read_carried_classifications(
    reader: ActiveGenomeIndexReader,
    *,
    evidence_db: Path,
    matches: Path,
    genome_build: str,
    operation: str,
    intent: str,
) -> JsonObject:
    """Classify every ClinVar record this genome carries, keyed by ClinVar variation.

    Returns the library install request unchanged when no ClinVar library can
    be read for this genome.
    """

    library = library_name_for_clinvar(genome_build)
    if not library_manager.status(library)["installed"]:
        return library_manager.missing_request(library, intent=intent, operation=operation, genome_build=genome_build)
    installed = library_manager.installed_version(library)
    library_version = installed.get("release")
    if release_date(library_version) is None:
        return {"status": "library_version_unavailable", "library": library}

    def unavailable(reason: str) -> JsonObject:
        return {"status": "source_unavailable", "reason": reason, "library": library, "library_version": library_version}

    materialized = static_annotation.match_static_clinvar_from_active_genome_index(
        reader,
        evidence_db=evidence_db,
        output=matches,
        genome_build=genome_build,
        operation=operation,
        intent=intent,
    )
    if materialized.get("status") == "source_unavailable":
        return unavailable(materialized["reason"])
    if materialized.get("status") == "requires_library_install":
        return materialized
    release = materialized["clinvar_evidence"]
    if release.get("source_version") != library_version or release.get("genome_build") != genome_build:
        return unavailable("release_identity_mismatch")
    if not release.get("record_count") or release.get("max_records") is not None:
        return unavailable("incomplete_clinvar_release")
    classifications: dict[str, JsonObject] = {}
    count = 0
    for match in _iter_jsonl(Path(str(materialized["output"]))):
        count += 1
        clinvar = match["clinvar"]
        if clinvar.get("source_version") != library_version:
            return unavailable("release_identity_mismatch")
        key, record = _variation_key(clinvar), _classification(match)
        if classifications.setdefault(key, record) != record:
            return unavailable("ambiguous_variation_identity")
    if count != materialized["stats"]["written_records"]:
        return unavailable("incomplete_match_records")
    reading: JsonObject = {
        "status": "completed",
        "library": library,
        "library_version": library_version,
        "classifications": classifications,
    }
    if installed.get("retrieved_at_utc"):
        reading["library_retrieved_at"] = installed["retrieved_at_utc"]
    return reading


def canonical_significance(clinical_significance: str | None) -> str:
    """A ClinVar significance label that compares equal across releases that spell it differently."""

    components = sorted(
        _RENAMED_SIGNIFICANCE.get(component.strip(), component.strip())
        for component in str(clinical_significance or "").split("|")
        if component.strip()
    )
    return "|".join(components)


def evidence_groups(clinical_significance: str | None) -> list[str]:
    """The ``clinvar.scan_candidates`` evidence groups a significance label belongs to, most reviewable first."""

    return _candidate_evidence_groups(Counter([canonical_significance(clinical_significance)]))


def _variation_key(clinvar: JsonObject) -> str:
    if clinvar.get("clinvar_id"):
        return str(clinvar["clinvar_id"])
    return f"{clinvar.get('chrom')}-{clinvar.get('pos')}-{clinvar.get('ref')}-{clinvar.get('alt')}"


def _classification(match: JsonObject) -> JsonObject:
    sample = match["sample_variant"]
    clinvar = match["clinvar"]
    # An array call states genotype letters only; ClinVar supplies the allele it matched.
    allele = (match.get("match_provenance") or {}).get("inferred_clinvar_allele") or sample
    classification = {
        "clinvar_id": clinvar.get("clinvar_id"),
        "allele_id": clinvar.get("allele_id"),
        "match_basis": (match.get("match_provenance") or {}).get("match_basis"),
        # Source formats name chromosomes "1" or "chr1"; one genome position reads the same from either.
        "chrom": _clean_chrom(sample.get("chrom")),
        "pos": sample.get("pos"),
        "ref": allele.get("ref"),
        "alt": allele.get("alt"),
        "rsid": sample.get("id"),
        "genotype": sample.get("genotype"),
        "genes": sorted(_gene_symbols(clinvar.get("gene_info") or "")),
        "conditions": clinvar.get("conditions"),
        "clinical_significance": clinvar.get("clinical_significance"),
        "review_status": clinvar.get("review_status"),
    }
    return {key: value for key, value in classification.items() if value not in (None, "", [])}
