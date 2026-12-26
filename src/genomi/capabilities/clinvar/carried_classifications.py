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
from ...active_genome_index.observations import format_observed_genotype, observed_alleles_from_vcf_genotype
from ...evidence.store.candidate_calls import resolve_sample_calls, sample_identifiers
from ...evidence.store.candidate_records import _candidate_evidence_groups
from ...evidence.store.helpers import _gene_symbols, _iter_jsonl, canonical_significance
from ...runtime.libraries import manager as library_manager
from ..variant.variant_lookup.parsing import _clean_chrom
from . import static_annotation
from .static_annotation.cache import library_name_for_clinvar

JsonObject = dict[str, Any]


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
    observations: dict[str, list[JsonObject]] = {}
    count = 0
    for match in _iter_jsonl(Path(str(materialized["output"]))):
        count += 1
        clinvar = match["clinvar"]
        if clinvar.get("source_version") != library_version:
            return unavailable("release_identity_mismatch")
        key, record = _variation_key(clinvar), _classification(match)
        if classifications.setdefault(key, record) != record:
            return unavailable("ambiguous_variation_identity")
        observations.setdefault(key, []).append({
            "sample_variant": match["sample_variant"], "match_provenance": match["match_provenance"],
        })
    if count != materialized["stats"]["written_records"]:
        return unavailable("incomplete_match_records")
    # Verify the release identity independently of source row ordering, aliases
    # and GT indices. A contradictory sample call qualifies just its own finding.
    for key, record in classifications.items():
        record.update(_sample_reading(observations.pop(key)))
    reading: JsonObject = {
        "status": "completed",
        "library": library,
        "library_version": library_version,
        "classifications": classifications,
    }
    if installed.get("retrieved_at_utc"):
        reading["library_retrieved_at"] = installed["retrieved_at_utc"]
    return reading


def evidence_groups(clinical_significance: str | None) -> list[str]:
    """The ``clinvar.scan_candidates`` evidence groups a significance label belongs to, most reviewable first."""

    return _candidate_evidence_groups(Counter([canonical_significance(clinical_significance)]))


def _variation_key(clinvar: JsonObject) -> str:
    if clinvar.get("clinvar_id"):
        return str(clinvar["clinvar_id"])
    return f"{clinvar.get('chrom')}-{clinvar.get('pos')}-{clinvar.get('ref')}-{clinvar.get('alt')}"


def observed_genotypes(record: JsonObject) -> list[str]:
    """Compare allele copies, retaining any explicit phase and ALT index mapping."""
    if record.get("observed_genotypes"):
        return record["observed_genotypes"]
    gt = record.get("genotype")
    if not gt:
        return []
    alts = ",".join(record.get("genotype_alts") or []) or record.get("alt")
    copies = observed_alleles_from_vcf_genotype(record.get("ref"), alts, gt)
    if not copies:
        return [gt]  # Array letters or an old snapshot without its full ALT key.
    return [format_observed_genotype(gt, copies) if "|" in gt else "/".join(sorted(copies))]


def _sample_reading(matches: list[JsonObject]) -> JsonObject:
    sample, provenance = resolve_sample_calls(matches)
    result: JsonObject = {"match_basis": provenance["primary_match_basis"], **sample_identifiers(sample)}
    if sample.get("genotype"):
        result["genotype"] = sample["genotype"]
    if provenance.get("sample_call_state") == "concordant":
        # Preserve the complete set of observed calls for history. A stricter
        # quality floor may select a different row to display for this allele.
        observations = {
            gt for call in provenance["sample_calls"]
            for gt in observed_genotypes({
                "genotype": call.get("genotype"), "ref": sample.get("ref"),
                "alt": call.get("agi_record_alt") or call.get("source_record_alt") or sample.get("alt"),
            })
        }
        if observations:
            result["observed_genotypes"] = sorted(observations)
    if state := provenance.get("sample_call_state"):
        result["sample_call_state"] = state
    if "locus_issues" in provenance:
        result["locus_issues"] = provenance["locus_issues"]
    return result


def _classification(match: JsonObject) -> JsonObject:
    sample = match["sample_variant"]
    clinvar = match["clinvar"]
    # An array call states genotype letters only; ClinVar supplies the allele it matched.
    allele = (match.get("match_provenance") or {}).get("inferred_clinvar_allele") or sample
    classification = {
        "clinvar_id": clinvar.get("clinvar_id"),
        "allele_id": clinvar.get("allele_id"),
        # Source formats name chromosomes "1" or "chr1"; one genome position reads the same from either.
        "chrom": _clean_chrom(sample.get("chrom")),
        "pos": sample.get("pos"),
        "ref": allele.get("ref"),
        "alt": allele.get("alt"),
        "genes": sorted(_gene_symbols(clinvar.get("gene_info") or "")),
        "conditions": clinvar.get("conditions"),
        "clinical_significance": clinvar.get("clinical_significance"),
        "review_status": clinvar.get("review_status"),
    }
    result = {key: value for key, value in classification.items() if value not in (None, "", [])}
    # Keep an explicit null when the release supplied no identifiers. Snapshots
    # from versions predating identifier capture have no such key.
    if "condition_identifiers" in clinvar:
        value = clinvar["condition_identifiers"]
        result["condition_identifiers"] = None if value in ("", ".") else value
    return result
