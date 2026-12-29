"""Read what one genome shows at each allele that has a ClinVar record.

Classification, review status and consequence stay with one ClinVar record.
Genotype and population frequencies describe the allele across its records.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any

from ...active_genome_index.reference_coverage import reference_issue
from ...coordinates import is_rsid
from ...evidence.store.candidate_calls import sample_identifiers
from ...evidence.store.clinvar_match_provenance import candidate_allele_from_match
from ...evidence.store.constants import LOW_PENETRANCE_CLINSIG, STRICT_PATHOGENIC_CLINSIG
from ...evidence.store.helpers import canonical_significance
from ...runtime.parameters.observations import DEPTH, GQ

JsonObject = dict[str, Any]
Allele = tuple[str, int, str, str]


PATHOGENIC = "pathogenic_or_likely_pathogenic"
CONFLICTING_WITH_PATHOGENIC = "conflicting_with_pathogenic_submission"
MIXED_PATHOGENIC = "mixed_pathogenic_and_conflicting_labels"
CONFLICTING = "conflicting_without_pathogenic_submission"
UNCERTAIN = "uncertain_significance"
BENIGN = "benign_or_likely_benign"
OTHER_CLASSIFICATION = "other_classification"

LOSS_OF_FUNCTION = "loss_of_function"
PROTEIN_ALTERING = "protein_altering"
OTHER_CONSEQUENCE = "other"
CONSEQUENCE_SOURCE = "clinvar_molecular_consequence"

CONFIDENT_CALL = "confident"
LOW_QUALITY_CALL = "low_quality"
QUALITY_NOT_REPORTED = "quality_not_reported"
ARRAY_GENOTYPE = "array_genotype_unconfirmed"
UNRESOLVED_CALL = "unresolved"
_CONFLICT_DISPLAY_LIMIT = 8

_LOSS_OF_FUNCTION_TERMS = frozenset(
    {
        "nonsense",
        "stop_gained",
        "frameshift_variant",
        "splice_donor_variant",
        "splice_acceptor_variant",
        "start_lost",
        "initiator_codon_variant",
        "initiatior_codon_variant",  # as ClinVar spells it
    }
)
_PROTEIN_ALTERING_TERMS = frozenset(
    {
        "missense_variant",
        "inframe_deletion",
        "inframe_insertion",
        "inframe_indel",
        "stop_lost",
        "protein_altering_variant",
    }
)
_REVIEW_STARS = {
    "practice_guideline": 4,
    "reviewed_by_expert_panel": 3,
    "criteria_provided,_multiple_submitters,_no_conflicts": 2,
    "criteria_provided,_single_submitter": 1,
    "criteria_provided,_conflicting_classifications": 1,
}
PATHOGENIC_SIGNALS = (PATHOGENIC, MIXED_PATHOGENIC, CONFLICTING_WITH_PATHOGENIC)
_CLASSIFICATION_ORDER = (*PATHOGENIC_SIGNALS, CONFLICTING, UNCERTAIN, OTHER_CLASSIFICATION, BENIGN)
_CLINVAR_FREQUENCY_FIELDS = (
    ("AF_EXAC", "ExAC"),
    ("AF_ESP", "GO-ESP"),
    ("AF_TGP", "1000 Genomes"),
)
_ARRAY_RECORD_KINDS = frozenset({"array_call", "array_no_call"})


def review_stars(review_status: str | None) -> int:
    """ClinVar's review status as its 0-4 star level."""

    return _REVIEW_STARS.get(str(review_status or ""), 0)


@lru_cache(maxsize=256)
def _label_class(clinical_significance: str | None) -> str:
    """Reduce a ClinVar classification label without combining different records."""

    text = canonical_significance(clinical_significance)
    # Comma-underscore introduces a qualifier such as low penetrance. An
    # unassigned comma-separated vector cannot supply an ALT-specific label.
    if re.search(r",(?!_)", text):
        return OTHER_CLASSIFICATION
    components = {part.strip() for part in re.split(r"[|/]", text) if part}
    contradictory = {"Benign", "Likely_benign", "Uncertain_significance", "Conflicting_classifications_of_pathogenicity"}
    if components & (STRICT_PATHOGENIC_CLINSIG | LOW_PENETRANCE_CLINSIG):
        return MIXED_PATHOGENIC if components & contradictory else PATHOGENIC
    if "Conflicting_classifications_of_pathogenicity" in components:
        return CONFLICTING
    if components & {"Benign", "Likely_benign"}:
        return BENIGN
    if "Uncertain_significance" in components:
        return UNCERTAIN
    return OTHER_CLASSIFICATION


def classification(record: JsonObject) -> str:
    """Only this record's own submissions can refine its conflicting label."""

    label = _label_class(record.get("clinical_significance"))
    if label == CONFLICTING:
        submissions = ",".join(_info_values(record.get("info", {}).get("CLNSIGCONF")))
        # VCF underscores can separate a term from its submission count.
        # A word inside a longer label conveys no positive assertion.
        pattern = r"(?:Pathogenic|Likely_pathogenic)(?:,_low_penetrance)?_?\([1-9]\d*\)"
        if any(re.fullmatch(pattern, text) for text in submissions.split("|")):
            return CONFLICTING_WITH_PATHOGENIC
    return label


def consequence(record: JsonObject) -> JsonObject | None:
    """The molecular consequence on this ClinVar record, with its class."""

    info = record["info"]
    terms = list(
        dict.fromkeys(value.split("|", 1)[-1] for value in _info_values(info.get("MC")) if value.split("|", 1)[-1])
    )
    if not terms:
        return None
    if _LOSS_OF_FUNCTION_TERMS.intersection(terms):
        consequence_class = LOSS_OF_FUNCTION
    elif _PROTEIN_ALTERING_TERMS.intersection(terms):
        consequence_class = PROTEIN_ALTERING
    else:
        consequence_class = OTHER_CONSEQUENCE
    return {"terms": terms, "class": consequence_class, "source": CONSEQUENCE_SOURCE}


def clinvar_reported_frequencies(records: list[JsonObject]) -> list[JsonObject]:
    """Retain distinct frequencies and their sources across records of one allele."""

    frequencies = []
    for field, source in _CLINVAR_FREQUENCY_FIELDS:
        reports: dict[float, set[str]] = {}
        for record in records:
            values = _info_values(record["info"].get(field))
            # An unresolved vector cannot be attributed to a particular ALT.
            if len(values) != 1:
                continue
            try:
                frequency = float(values[0])
            except ValueError:
                continue
            if not 0 <= frequency <= 1:
                continue
            identifiers = reports.setdefault(frequency, set())
            if record.get("clinvar_id"):
                identifiers.add(record["clinvar_id"])
        for frequency, identifiers in sorted(reports.items()):
            report = {"source": source, "reported_by": "clinvar", "allele_frequency": frequency}
            if len(records) > 1 and identifiers:
                report["clinvar_ids"] = sorted(identifiers)
            frequencies.append(report)
    return frequencies


def _clinvar_rsids(record: JsonObject) -> set[str]:
    info = record["info"]
    values = [part for value in _info_values(info.get("RS")) for part in value.split("|")]
    return {rsid for value in values if is_rsid(rsid := f"rs{value.removeprefix('rs')}")}


def clinvar_allele(record: JsonObject) -> Allele:
    """Group chromosome aliases in the ClinVar build without changing sample coordinates."""
    chrom = str(record["chrom"]).removeprefix("chr")
    return ("MT" if chrom == "M" else chrom, int(record["pos"]), str(record["ref"]), str(record["alt"]))


def clinvar_library(build: str, release: JsonObject) -> JsonObject:
    """Cite the input file once, even when the result has no candidate rows."""
    library = {"library": f"clinvar-{build.lower()}", "state": "installed", "release": release["release"]}
    if release.get("source_sha256"):
        library["source_sha256"] = release["source_sha256"]
    return library


def clinvar_evidence(record: JsonObject) -> JsonObject:
    """The ClinVar fields shown beside a variant row."""

    conditions = [
        condition.replace("_", " ")
        for condition in str(record.get("conditions") or "").split("|")
        if condition and condition not in {"not_provided", "not_specified"}
    ]
    evidence: JsonObject = {
        "clinvar_id": record.get("clinvar_id"),
        "clinical_significance": record.get("clinical_significance"),
        "classification": classification(record),
        "review_status": record.get("review_status"),
        "review_stars": review_stars(record.get("review_status")),
    }
    if conditions:
        evidence["conditions"] = conditions
    return evidence


def quality_issue(sample: JsonObject) -> str | None:
    if sample.get("record_kind") in _ARRAY_RECORD_KINDS:
        return None
    return reference_issue(sample, min_depth=DEPTH.value(), min_genotype_quality=GQ.value())


def genotype_evidence(match: JsonObject, support: JsonObject, issue: str | None) -> JsonObject:
    """Keep the matched GT for review, but infer copies only from a resolved allele."""
    sample = match["sample_variant"]
    site = support["site_observation"]
    # The resolver can choose a different eligible duplicate. Keep GT and
    # metrics together, including when two observations disagree.
    if site.get("alt_allele_count"):
        observation = support["sample_observation"]
        is_array = site["record_type"] == "consumer_array"
    else:
        observation = sample
        is_array = sample.get("record_kind") in _ARRAY_RECORD_KINDS
    evidence = {
        key: observation[key] for key in ("genotype", "depth", "genotype_quality")
        if observation.get(key) is not None
    }
    evidence["call_source"] = "consumer_array" if is_array else "sequencing_variant_call"
    if issue:
        if issue in {"low_depth", "low_genotype_quality", "filtered"}:
            confidence = LOW_QUALITY_CALL
        elif issue in {"missing_depth", "missing_genotype_quality"}:
            confidence = QUALITY_NOT_REPORTED
        else:
            confidence = UNRESOLVED_CALL
        evidence.update(zygosity="unresolved", call_confidence=confidence, issue=issue)
        if conflicts := site.get("observed_genotypes"):
            evidence["observed_genotypes"] = conflicts[:_CONFLICT_DISPLAY_LIMIT]
            if len(conflicts) > _CONFLICT_DISPLAY_LIMIT:
                evidence["observed_genotype_count"] = len(conflicts)
        return evidence
    copies = site["alt_allele_count"]
    ploidy = len(site["allele_bases"])
    zygosity = "homozygous" if copies == ploidy else "heterozygous"
    evidence.update(
        call_confidence=ARRAY_GENOTYPE if is_array else CONFIDENT_CALL,
        ploidy=ploidy,
        alt_allele_count=copies,
        zygosity="haploid" if ploidy == 1 else zygosity,
    )
    return evidence


def diploid_heterozygote(genotype: JsonObject) -> bool:
    return genotype.get("ploidy") == 2 and genotype["zygosity"] == "heterozygous"


def variant_identity(match: JsonObject) -> JsonObject:
    """Where the allele sits in this genome's own build."""

    sample = match["sample_variant"]
    record = match["clinvar"]
    native = candidate_allele_from_match(match, sample)
    identity: JsonObject = {
        "chrom": str(sample["chrom"]),
        "pos": int(sample["pos"]),
        "ref": str(native["ref"]),
        "alt": str(native["alt"]),
        "genome_build": sample.get("genome_build"),
    }
    labels = sample_identifiers({"id": sample.get("id")})
    if labels:
        identity.update(labels)
    elif len(rsids := _clinvar_rsids(record)) == 1:
        identity["rsid"] = next(iter(rsids))
    if record.get("hgvs"):
        identity["hgvs"] = record["hgvs"]
    return identity


def row_id(identity: JsonObject) -> str:
    return f"{identity['chrom']}-{identity['pos']}-{identity['ref']}-{identity['alt']}"


def preferred_match(current: JsonObject | None, candidate: JsonObject) -> JsonObject:
    """Choose among eligible records, including stable ties with missing or repeated IDs."""
    if current is None:
        return candidate
    return min(current, candidate, key=_match_rank)


def _match_rank(match: JsonObject) -> tuple[Any, ...]:
    record = match["clinvar"]
    return (
        _CLASSIFICATION_ORDER.index(classification(record)),
        -review_stars(record.get("review_status")),
        quality_issue(match["sample_variant"]) is not None,
        record.get("clinvar_id") or "",
        record.get("allele_id") or "",
        json.dumps(match, sort_keys=True),
    )


def _info_values(value: Any) -> list[str]:
    if value is None:
        return []
    values = value if isinstance(value, list) else str(value).split(",")
    return [str(item).strip() for item in values if str(item).strip()]
