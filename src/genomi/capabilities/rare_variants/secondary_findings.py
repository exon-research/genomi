"""Screen one genome against the ACMG secondary-findings gene list.

The screen looks for the ClinVar pathogenic and likely pathogenic variants the
list reports in each gene. A variant can only be called absent where the
genome source holds a confident call, so every gene reports how many of its
listed variants were assessed and how many were not, and why.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...evidence import envelope as _env
from ...evidence.store import clinvar_records
from ...runtime import liftover
from . import acmg_secondary_findings as acmg
from . import observed_variants as observed

JsonObject = dict[str, Any]
Site = tuple[str, int]

CAPABILITY_ID = "rare-variants"
SCREEN_OPERATION = "rare_variants.screen_secondary_findings"
LIST_GENES_OPERATION = "rare_variants.list_secondary_findings_genes"

MEETS_REPORTING_RULE = "meets_reporting_rule"
TWO_VARIANTS_PHASE_UNKNOWN = "two_variants_in_gene_phase_unknown"
SINGLE_COPY_BELOW_RULE = "single_copy_carrier_below_reporting_rule"
ZYGOSITY_UNRESOLVED = "zygosity_unresolved"

GENE_REPORTABLE_OBSERVED = "listed_variant_observed"
GENE_CARRIER_OBSERVED = "carrier_variant_observed_below_reporting_rule"
GENE_NONE_OBSERVED_ALL_ASSESSED = "none_observed_all_listed_variants_assessed"
GENE_NONE_OBSERVED_PARTLY_ASSESSED = "none_observed_some_listed_variants_not_assessed"
GENE_NOT_ASSESSED = "not_assessed"
GENE_NO_LISTED_VARIANTS = "no_listed_variants_in_installed_clinvar"

NOT_ASSESSED_NOT_ON_ARRAY = "position_not_on_array"
NOT_ASSESSED_REFERENCE_NOT_RECORDED = "reference_calls_not_recorded_by_genome_source"
NOT_ASSESSED_NOT_COVERED = "position_not_covered_by_genome_source"
NOT_ASSESSED_NO_CALL = "no_call_at_position"
NOT_ASSESSED_LOW_QUALITY = "low_quality_call_at_position"
NOT_ASSESSED_ARRAY_ALLELE = "array_does_not_assay_this_allele"
NOT_ASSESSED_COORDINATES = "position_not_convertible_to_genome_build"

_NO_RECORD_REASON_BY_SCOPE = {
    "array_positions": NOT_ASSESSED_NOT_ON_ARRAY,
    "variant_sites_only": NOT_ASSESSED_REFERENCE_NOT_RECORDED,
    "variant_sites_and_reference_blocks": NOT_ASSESSED_NOT_COVERED,
}
_SITE_STATE_REASONS = {
    "no_call": NOT_ASSESSED_NO_CALL,
    "low_quality_call": NOT_ASSESSED_LOW_QUALITY,
    "conflicting_calls": "conflicting_calls_at_position",
}
_TWO_COPY_RULES = {acmg.TWO_COPIES, acmg.HFE_C282Y_TWO_COPIES}


def list_secondary_findings_genes() -> JsonObject:
    """Return the declared gene list, its source, and what the screen leaves out."""

    return {
        "capability": CAPABILITY_ID,
        "coverage_state": "data_returned",
        "secondary_findings_list": {**acmg.LIST_SOURCE, "gene_count": len(acmg.GENES)},
        "genes": acmg.gene_list(),
        "reporting_rules": list(acmg.REPORTING_RULES),
        "not_covered_by_screen": list(acmg.NOT_COVERED_BY_SCREEN),
    }


def screen_secondary_findings(
    reader: ActiveGenomeIndexReader,
    *,
    matches_path: Path,
    evidence_db: Path,
    genome_build: str,
) -> JsonObject:
    """Report listed variants this genome carries and, per gene, what was assessable."""

    release = clinvar_records.imported_clinvar_release(evidence_db)
    matches: list[JsonObject] = []
    clinvar_build = None
    for match in clinvar_records.iter_clinvar_matches(matches_path):
        clinvar_build = clinvar_build or match["clinvar"]["genome_build"]
        if acmg.GENES.keys() & set(observed.gene_symbols(match["clinvar"].get("gene_info"))):
            matches.append(match)
    clinvar_build = str(clinvar_build or release["genome_build"] or genome_build)
    listed = _listed_variants(evidence_db, clinvar_build)
    listed_alleles = set().union(*listed.values())
    matches = [match for match in matches if observed.clinvar_allele(match) in listed_alleles]
    info_by_allele = clinvar_records.clinvar_info_for_alleles(
        evidence_db, (observed.clinvar_allele(match) for match in matches), genome_build=clinvar_build
    )
    best = observed.best_matches_by_allele(matches, info_by_allele)

    callset_scope = reader.callset_scope()
    sites = sorted({(allele[0], allele[1]) for allele in listed_alleles})
    agi_sites = _sites_in_agi_build(sites, clinvar_build, genome_build)
    convertible = [site for site in sites if agi_sites[site] is not None]
    calls = dict(
        zip(convertible, reader.classify_site_calls([agi_sites[site] for site in convertible]), strict=True)
    )

    findings: list[JsonObject] = []
    unresolved: list[JsonObject] = []
    genes: list[JsonObject] = []
    for gene in sorted(acmg.GENES):
        definition = acmg.GENES[gene]
        gene_findings = []
        not_assessed: Counter[str] = Counter()
        for allele in sorted(listed.get(gene, ())):
            # An allele join alone cannot settle contradictory or weak calls.
            # Apply the site assessment before counting either copy of a pair.
            reason = _not_assessed_reason(allele, calls.get(allele[:2]), callset_scope)
            if allele in best:
                finding = _finding(best[allele], info_by_allele.get(allele, {}), definition)
                genotype = finding["genotype"]
                if genotype["call_confidence"] in {observed.LOW_QUALITY_CALL, observed.QUALITY_NOT_REPORTED} and not reason:
                    reason = NOT_ASSESSED_LOW_QUALITY
                if reason:
                    genotype["call_confidence"] = "unresolved"
                    unresolved.append({**finding, "reason": reason})
                else:
                    gene_findings.append(finding)
            if reason:
                not_assessed[reason] += 1
        _set_reporting_fit(gene_findings, definition["reporting_rule"])
        findings.extend(gene_findings)
        listed_count = len(listed.get(gene, ()))
        gene_row: JsonObject = {
            "gene": gene,
            "condition": definition["condition"],
            "screen_state": _gene_screen_state(gene_findings, listed_count, sum(not_assessed.values())),
            "listed_clinvar_variant_count": listed_count,
            "assessed_variant_count": listed_count - sum(not_assessed.values()),
            "not_assessed_variant_count": sum(not_assessed.values()),
        }
        if not_assessed:
            gene_row["not_assessed_reasons"] = dict(not_assessed)
        if gene_findings:
            gene_row["observed_variant_row_ids"] = [finding["row_id"] for finding in gene_findings]
        genes.append(gene_row)

    state_counts = Counter(gene["screen_state"] for gene in genes)
    listed_total = sum(gene["listed_clinvar_variant_count"] for gene in genes)
    assessed_total = sum(gene["assessed_variant_count"] for gene in genes)
    not_assessed_total = listed_total - assessed_total
    reportable = [finding for finding in findings if finding["acmg_reporting_fit"] != SINGLE_COPY_BELOW_RULE]
    result: JsonObject = {
        "capability": CAPABILITY_ID,
        "status": "completed",
        "coverage_state": "data_returned" if findings or unresolved else "in_scope_empty",
        "genome_build": genome_build,
        "secondary_findings_list": {**acmg.LIST_SOURCE, "gene_count": len(acmg.GENES)},
        "findings": findings,
        "genes": genes,
        "not_covered_by_screen": list(acmg.NOT_COVERED_BY_SCREEN),
    }
    if unresolved:
        result["unresolved_matches"] = unresolved
    coverage = _env._coverage(
        libraries=[{"library": f"clinvar-{clinvar_build.lower()}", "state": "installed", "release": release["release"]}],
        consulted_sources=["active_genome_index", "clinvar", "acmg_secondary_findings_list"],
    )
    coverage.update(
        {
            "genome_source_scope": callset_scope,
            "listed_clinvar_variant_count": listed_total,
            "assessed_variant_count": assessed_total,
            "not_assessed_variant_count": not_assessed_total,
            "not_assessed_reasons": dict(
                sum((Counter(gene.get("not_assessed_reasons", {})) for gene in genes), Counter())
            ),
            "gene_screen_state_counts": dict(state_counts),
        }
    )
    envelope_fields: JsonObject = {
        "operation": SCREEN_OPERATION,
        "query_scope": {"genome_build": genome_build, "gene_list": acmg.LIST_VERSION, "gene_count": len(acmg.GENES)},
        "personal_context": _env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        "coverage": coverage,
        "observations": {
            "observed_listed_variant_count": len(findings),
            "variants_meeting_or_possibly_meeting_reporting_rule": len(reportable),
            "carrier_variants_below_reporting_rule": len(findings) - len(reportable),
        },
    }
    guidance = []
    next_actions: list[JsonObject] = []
    if not_assessed_total:
        guidance.append("listed_variants_not_assessed:do_not_report_as_variant_absent")
    if callset_scope == "variant_sites_only" and not_assessed_total:
        guidance.append("variant_sites_only_genome_source:parse_gvcf_or_alignment_to_assess_absence")
        next_actions.append({"action": "parse_genome_source_with_reference_calls", "operation": "genomi.parse_source"})
    envelope_fields["next_actions"] = next_actions
    if any(finding["genotype"]["call_confidence"] != observed.CONFIDENT_CALL for finding in findings):
        guidance.append("unconfirmed_genotype:recommend_clinical_test_before_acting")
    if any(finding["clinvar"]["review_stars"] == 0 for finding in findings):
        guidance.append("clinvar_assertion_without_review_criteria:treat_as_unconfirmed_lead")
    scope_code = "screen_scope:report_what_the_screen_does_not_cover"
    if reportable:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.NEEDS_CLINICAL_CONFIRMATION,
            guidance=[
                "listed_variant_observed:recommend_clinical_confirmation_before_acting",
                *(
                    ["two_variants_in_one_gene_phase_unknown:do_not_state_both_gene_copies_affected"]
                    if any(finding["acmg_reporting_fit"] == TWO_VARIANTS_PHASE_UNKNOWN for finding in findings)
                    else []
                ),
                scope_code,
                *guidance,
            ],
            **envelope_fields,
        )
    elif findings:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.SCOPED_ANSWER_ONLY,
            guidance=["carrier_variant_below_reporting_rule:report_as_carrier_not_as_secondary_finding", scope_code, *guidance],
            **envelope_fields,
        )
    elif assessed_total:
        result["evidence_envelope"] = _env.empty_consulted_scope(
            guidance=[
                "no_listed_variant_observed:state_assessed_and_not_assessed_counts_without_ruling_out_condition",
                scope_code,
                *guidance,
            ],
            **envelope_fields,
        )
    else:
        result["evidence_envelope"] = _env.not_assessed(
            reason="no listed variant could be assessed from this genome source",
            guidance=guidance or ["no_listed_variants_in_installed_clinvar:check_clinvar_library"],
            **envelope_fields,
        )
    return result


def _listed_variants(evidence_db: Path, clinvar_build: str) -> dict[str, set[observed.Allele]]:
    """The ClinVar alleles each gene's reporting rule covers."""

    site_specific_genes = [
        gene for gene, definition in acmg.GENES.items() if definition["reporting_rule"] == acmg.HFE_C282Y_TWO_COPIES
    ]
    listed: dict[str, set[observed.Allele]] = {}
    for genes, pathogenic_labelled_only in (
        ([gene for gene in acmg.GENES if gene not in site_specific_genes], True),
        (site_specific_genes, False),
    ):
        for record in clinvar_records.iter_clinvar_records_for_genes(
            evidence_db, genes, genome_build=clinvar_build, pathogenic_labelled_only=pathogenic_labelled_only
        ):
            rule = acmg.GENES[record["gene"]]["reporting_rule"]
            info = record["info"]
            if rule == acmg.HFE_C282Y_TWO_COPIES:
                covered = acmg.HFE_C282Y_RSID in observed.rsids(info)
            else:
                covered = observed.classification(record["clinical_significance"], info) == observed.PATHOGENIC
                if covered and rule == acmg.TRUNCATING_ONE_COPY:
                    covered = (observed.consequence(info) or {}).get("class") == observed.LOSS_OF_FUNCTION
            if covered:
                listed.setdefault(record["gene"], set()).add(
                    (str(record["chrom"]), int(record["pos"]), str(record["ref"]), str(record["alt"]))
                )
    return listed


def _sites_in_agi_build(sites: list[Site], clinvar_build: str, agi_build: str) -> dict[Site, Site | None]:
    if liftover.normalize_build(clinvar_build) == liftover.normalize_build(agi_build):
        return {site: site for site in sites}
    try:
        lifter = liftover.get_liftover(clinvar_build, agi_build)
    except liftover.LiftoverConfigurationError:
        return dict.fromkeys(sites)
    converted: dict[Site, Site | None] = {}
    for site in sites:
        lifted = lifter.lift_position_full(*site)
        converted[site] = (lifted[0], lifted[1]) if lifted is not None and lifted[2] == "+" else None
    return converted


def _not_assessed_reason(allele: observed.Allele, call: JsonObject | None, callset_scope: str) -> str | None:
    """Why this genome source cannot show whether it carries ``allele``; ``None`` when it can."""

    if call is None:
        return NOT_ASSESSED_COORDINATES
    if call["state"] == "no_record":
        return _NO_RECORD_REASON_BY_SCOPE[callset_scope]
    if call["state"] != "called":
        return _SITE_STATE_REASONS[call["state"]]
    if call["record_kind"] == "array_call" and not (len(allele[2]) == 1 and len(allele[3]) == 1):
        return NOT_ASSESSED_ARRAY_ALLELE
    return None


def _finding(match: JsonObject, info: JsonObject, definition: JsonObject) -> JsonObject:
    identity = observed.variant_identity(match, info)
    finding: JsonObject = {
        "row_id": observed.row_id(identity),
        "gene": definition["gene"],
        "condition": definition["condition"],
        "inheritance": definition["inheritance"],
        "reporting_rule": definition["reporting_rule"],
        "variant": identity,
        "genotype": observed.genotype_evidence(match),
        "clinvar": observed.clinvar_evidence(match["clinvar"], info),
    }
    consequence = observed.consequence(info)
    if consequence:
        finding["consequence"] = consequence
    return finding


def _set_reporting_fit(gene_findings: list[JsonObject], rule: str) -> None:
    for finding in gene_findings:
        zygosity = finding["genotype"]["zygosity"]
        if zygosity == "unresolved":
            fit = ZYGOSITY_UNRESOLVED
        elif rule not in _TWO_COPY_RULES or zygosity in {"homozygous", "hemizygous"}:
            fit = MEETS_REPORTING_RULE
        elif len(gene_findings) > 1:
            fit = TWO_VARIANTS_PHASE_UNKNOWN
        else:
            fit = SINGLE_COPY_BELOW_RULE
        finding["acmg_reporting_fit"] = fit
        if fit == TWO_VARIANTS_PHASE_UNKNOWN:
            finding["phase"] = "unknown"


def _gene_screen_state(gene_findings: list[JsonObject], listed_count: int, not_assessed_count: int) -> str:
    if any(finding["acmg_reporting_fit"] != SINGLE_COPY_BELOW_RULE for finding in gene_findings):
        return GENE_REPORTABLE_OBSERVED
    if gene_findings:
        return GENE_CARRIER_OBSERVED
    if not listed_count:
        return GENE_NO_LISTED_VARIANTS
    if not_assessed_count == listed_count:
        return GENE_NOT_ASSESSED
    if not_assessed_count:
        return GENE_NONE_OBSERVED_PARTLY_ASSESSED
    return GENE_NONE_OBSERVED_ALL_ASSESSED
