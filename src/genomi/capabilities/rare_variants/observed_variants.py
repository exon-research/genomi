"""Read what one genome shows at each allele that has a ClinVar record.

One observed variant joins the genotype the genome source reported with the
ClinVar record of the same allele: classification, review status, molecular
consequence, and the population frequencies ClinVar carries.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from ...active_genome_index.reference_coverage import reference_issue
from ...runtime.parameters.observations import DEPTH, GQ

JsonObject = dict[str, Any]
Allele = tuple[str, int, str, str]


PATHOGENIC = "pathogenic_or_likely_pathogenic"
CONFLICTING_WITH_PATHOGENIC = "conflicting_with_pathogenic_submission"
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
_CLASSIFICATION_ORDER = (PATHOGENIC, CONFLICTING_WITH_PATHOGENIC, CONFLICTING, UNCERTAIN, OTHER_CLASSIFICATION, BENIGN)
_CLINVAR_FREQUENCY_FIELDS = (
    ("AF_EXAC", "ExAC"),
    ("AF_ESP", "GO-ESP"),
    ("AF_TGP", "1000 Genomes"),
)
_ARRAY_RECORD_KINDS = frozenset({"array_call", "array_no_call"})


def review_stars(review_status: str | None) -> int:
    """ClinVar's review status as its 0-4 star level."""

    return _REVIEW_STARS.get(str(review_status or ""), 0)


def classification(clinical_significance: str | None, info: JsonObject) -> str:
    """Reduce a ClinVar classification string to the class the screens act on."""

    text = str(clinical_significance or "")
    components = {part.split(",")[0] for part in re.split(r"[|/]", text) if part}
    if components & {"Pathogenic", "Likely_pathogenic"}:
        return PATHOGENIC
    if "Conflicting_classifications_of_pathogenicity" in components:
        submissions = ",".join(_info_values(info.get("CLNSIGCONF")))
        return CONFLICTING_WITH_PATHOGENIC if re.search(r"athogenic[^|(]*\(", submissions) else CONFLICTING
    if components & {"Benign", "Likely_benign"}:
        return BENIGN
    if "Uncertain_significance" in components:
        return UNCERTAIN
    return OTHER_CLASSIFICATION


def consequence(info: JsonObject) -> JsonObject | None:
    """The molecular consequence ClinVar records for an allele, with its class."""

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


def clinvar_reported_frequencies(info: JsonObject) -> list[JsonObject]:
    """Population allele frequencies carried on the ClinVar record itself."""

    frequencies = []
    for field, source in _CLINVAR_FREQUENCY_FIELDS:
        for value in _info_values(info.get(field))[:1]:
            try:
                frequencies.append({"source": source, "reported_by": "clinvar", "allele_frequency": float(value)})
            except ValueError:
                continue
    return frequencies


def rsids(info: JsonObject) -> list[str]:
    values = [part for value in _info_values(info.get("RS")) for part in value.split("|")]
    return [f"rs{value.removeprefix('rs')}" for value in values if value and value != "."]


def gene_symbols(gene_info: str | None) -> list[str]:
    symbols = [token.split(":", 1)[0].strip().upper() for token in str(gene_info or "").split("|")]
    return list(dict.fromkeys(symbol for symbol in symbols if symbol))


def clinvar_allele(match: JsonObject) -> Allele:
    """The matched allele in the coordinates of the installed ClinVar release."""

    record = match["clinvar"]
    return (str(record["chrom"]), int(record["pos"]), str(record["ref"]), str(record["alt"]))


def clinvar_evidence(record: JsonObject, info: JsonObject) -> JsonObject:
    """The ClinVar fields shown beside a variant row."""

    conditions = [
        condition.replace("_", " ")
        for condition in str(record.get("conditions") or "").split("|")
        if condition and condition not in {"not_provided", "not_specified"}
    ]
    evidence: JsonObject = {
        "clinvar_id": record.get("clinvar_id"),
        "clinical_significance": record.get("clinical_significance"),
        "classification": classification(record.get("clinical_significance"), info),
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


def variant_identity(match: JsonObject, info: JsonObject) -> JsonObject:
    """Where the allele sits in this genome's own build."""

    sample = match["sample_variant"]
    record = match["clinvar"]
    identity: JsonObject = {
        "chrom": str(sample["chrom"]),
        "pos": int(sample["pos"]),
        "ref": str(record["ref"]),
        "alt": str(record["alt"]),
        "genome_build": sample.get("genome_build"),
    }
    sample_rsid = sample.get("id")
    rsid = sample_rsid if sample_rsid and str(sample_rsid) != "." else next(iter(rsids(info)), None)
    if rsid:
        identity["rsid"] = rsid
    if record.get("hgvs"):
        identity["hgvs"] = record["hgvs"]
    return identity


def row_id(identity: JsonObject) -> str:
    return f"{identity['chrom']}-{identity['pos']}-{identity['ref']}-{identity['alt']}"


def best_matches_by_allele(matches: Iterable[JsonObject], info_by_allele: dict[Allele, JsonObject]) -> dict[Allele, JsonObject]:
    """Keep, per allele, the ClinVar record with the strongest classification and review."""

    best: dict[Allele, tuple[tuple[int, int, bool], JsonObject]] = {}
    for match in matches:
        allele = clinvar_allele(match)
        record = match["clinvar"]
        rank = (
            _CLASSIFICATION_ORDER.index(classification(record.get("clinical_significance"), info_by_allele.get(allele, {}))),
            -review_stars(record.get("review_status")),
            quality_issue(match["sample_variant"]) is not None,
        )
        if allele not in best or rank < best[allele][0]:
            best[allele] = (rank, match)
    return {allele: match for allele, (_rank, match) in best.items()}


def _info_values(value: Any) -> list[str]:
    if value is None:
        return []
    values = value if isinstance(value, list) else str(value).split(",")
    return [str(item).strip() for item in values if str(item).strip()]
