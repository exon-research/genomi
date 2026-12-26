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
from ...active_genome_index.reference_coverage import LIMITED_MINIMUM, LIMITED_REFERENCE
from ...runtime.parameters.observations import BLOCK_DEPTH, DEPTH, GQ, GROUPS
from .assessability import allele_reasons, matched_genotypes
from . import acmg_secondary_findings as acmg
from . import observed_variants as observed

JsonObject = dict[str, Any]

CAPABILITY_ID = "rare-variants"
SCREEN_OPERATION = "rare_variants.screen_secondary_findings"
LIST_GENES_OPERATION = "rare_variants.list_secondary_findings_genes"

MEETS_REPORTING_RULE = "meets_reporting_rule"
TWO_VARIANTS_PHASE_UNKNOWN = "two_variants_in_gene_phase_unknown"
SINGLE_COPY_BELOW_RULE = "single_copy_carrier_below_reporting_rule"
PLOIDY_UNRESOLVED = "reporting_rule_unresolved_for_ploidy"
_REPORTABLE_FITS = {MEETS_REPORTING_RULE, TWO_VARIANTS_PHASE_UNKNOWN}

GENE_REPORTABLE_OBSERVED = "listed_variant_observed"
GENE_CARRIER_OBSERVED = "carrier_variant_observed_below_reporting_rule"
GENE_UNRESOLVED_OBSERVED = "listed_variant_observed_reporting_fit_unresolved"
GENE_NONE_OBSERVED_ALL_ASSESSED = "none_observed_all_listed_variants_assessed"
GENE_NONE_OBSERVED_PARTLY_ASSESSED = "none_observed_some_listed_variants_not_assessed"
GENE_NOT_ASSESSED = "not_assessed"
GENE_NO_LISTED_VARIANTS = "no_listed_variants_in_installed_clinvar"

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
    agi_id: str,
    custom_db: bool,
    matches_path: Path,
    evidence_db: Path,
    release: JsonObject,
    genome_build: str,
    fastq_pair: list[str] | None = None,
) -> JsonObject:
    """Report listed variants this genome carries and, per gene, what was assessable."""

    matches: dict[tuple[str, observed.Allele], JsonObject] = {}
    clinvar_build = None
    for match in clinvar_records.iter_clinvar_matches(matches_path):
        record = match["clinvar"]
        clinvar_build = clinvar_build or record["genome_build"]
        for gene in observed.gene_symbols(record.get("gene_info")):
            if gene in acmg.GENES and _covered_by_rule(record, gene):
                key = (gene, observed.clinvar_allele(record))
                matches[key] = observed.preferred_match(matches.get(key), match)
    clinvar_build = str(clinvar_build or release["genome_build"] or genome_build)
    listed = listed_variants(evidence_db, clinvar_build)
    listed_alleles = set().union(*listed.values())
    # Only the sample observation is shared between genes at the same allele.
    samples = {
        allele: match for (gene, allele), match in sorted(matches.items()) if allele in listed.get(gene, ())
    }
    genotypes = matched_genotypes(reader, samples)

    callset_scope = reader.callset_scope()
    reasons = allele_reasons(
        reader, listed_alleles, genotypes, callset_scope, clinvar_build, genome_build,
        min_block_depth=BLOCK_DEPTH.default if DEPTH.value() != DEPTH.default else None,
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
            reason = reasons[allele]
            if match := matches.get((gene, allele)):
                finding = _finding(match, definition, genotypes[allele])
                if reason:
                    finding["genotype"] = {
                        key: value for key, value in genotypes[allele].items()
                        if key not in {"issue", "alt_allele_count", "ploidy"}
                    }
                    finding["genotype"].update(call_confidence=observed.UNRESOLVED_CALL, zygosity="unresolved")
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
    fits = Counter(finding["acmg_reporting_fit"] for finding in findings)
    reportable = sum(fits[fit] for fit in _REPORTABLE_FITS)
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
        libraries=[observed.clinvar_library(clinvar_build, release)],
        consulted_sources=["active_genome_index", "clinvar", "acmg_secondary_findings_list"],
    )
    coverage.update(
        {
            "genome_source_scope": callset_scope,
            "min_depth": DEPTH.value(),
            "min_genotype_quality": GQ.value(),
            "limited_reference_min_depth": LIMITED_MINIMUM,
            "listed_clinvar_variant_count": listed_total,
            "assessed_variant_count": assessed_total,
            "not_assessed_variant_count": not_assessed_total,
            "not_assessed_reasons": dict(
                sum((Counter(gene.get("not_assessed_reasons", {})) for gene in genes), Counter())
            ),
            "gene_screen_state_counts": dict(state_counts),
        }
    )
    if BLOCK_DEPTH.value() != BLOCK_DEPTH.default:
        projected = allele_reasons(
            reader, listed_alleles, genotypes, callset_scope, clinvar_build, genome_build,
            min_block_depth=BLOCK_DEPTH.value(),
        )
        for gene_row in genes:
            alleles = listed.get(gene_row["gene"], ())
            gene_row["block_depth_sensitivity"] = {
                "assessed_variant_count": sum(projected[allele] is None for allele in alleles)
            }
        coverage["block_depth_sensitivity"] = {
            "min_block_depth": BLOCK_DEPTH.value(),
            "assessed_variant_count": sum(g["block_depth_sensitivity"]["assessed_variant_count"] for g in genes),
        }
    envelope_fields: JsonObject = {
        "operation": SCREEN_OPERATION,
        "query_scope": {"genome_build": genome_build, "gene_list": acmg.LIST_VERSION, "gene_count": len(acmg.GENES)},
        "personal_context": _env._personal_context(uses_personal_dna=True, source="active_genome_index"),
        "coverage": coverage,
        "observations": {
            "observed_listed_variant_count": len(findings),
            "variants_meeting_or_possibly_meeting_reporting_rule": reportable,
            "carrier_variants_below_reporting_rule": fits[SINGLE_COPY_BELOW_RULE],
            "variants_with_unresolved_reporting_fit": fits[PLOIDY_UNRESOLVED],
        },
    }
    guidance = []
    if "block_depth_sensitivity" in coverage:
        guidance.append("hypothetical_block_depth:do_not_infer_clinical_genotype_or_disease_exclusion")
    next_actions: list[JsonObject] = []
    from .read_review import retained, supplement
    from .gap_review import assess_gaps
    if fastq_pair is not None:
        review = supplement(reader, fastq_pair, listed, reasons, genome_build, clinvar_build)
        if review["status"] == "requires_library_install":
            return review
        reviews = [review]
    else:
        reviews = retained(reader, listed, reasons, genome_build, clinvar_build)
    if assess_gaps(reader, reviews, result, coverage, listed, reasons, samples,
                   same_build=genome_build == clinvar_build == reader.genome_build):
        guidance.append("technical_read_assessment:do_not_infer_clinical_genotype_or_disease_exclusion")
    if "structural_review" in result:
        guidance.append("long_deletion_review:verify_breakpoints_and_copy_number_before_genotyping")
    if reviews:
        if len(reviews) == 1:
            result["read_review"] = reviews[0]
        else:
            result["read_reviews"] = reviews
        if reviews[0]["status"] == "completed":
            coverage["consulted_sources"].append("paired_fastq" if fastq_pair else "agi_read_panels")
            if len(reviews) == 1:
                coverage["read_review_state_counts"] = reviews[0]["state_counts"]
            envelope_fields["observations"]["candidates_with_alternate_read_support"] = len({
                (x["gene"], x["chrom"], x["pos"], x["ref"], x["alt"])
                for item in reviews for x in item["rows"] if (x.get("alternate_pairs") or 0) > 0
            })
            guidance.append("targeted_read_support_only:do_not_infer_genotype_or_variant_absence")
            if any(item.get("unretained_target_count") for item in reviews):
                guidance.append("targets_outside_retained_panel:do_not_infer_read_absence")
    elif not_assessed_total:
        settings = {
            parameter.name: parameter.value()
            for group in ("genotype_quality", "retained_reads", "threshold_comparison", "block_sensitivity")
            for parameter in GROUPS[group]
        }
        next_actions.append({
            "action": "review_unassessed_alleles_with_approved_fastq_pair",
            "operation": SCREEN_OPERATION,
            "params": {"agi_id": agi_id, **settings},
            "required_params": ["fastq_pair", *(["db"] if custom_db else [])],
        })
    if coverage["not_assessed_reasons"].get(LIMITED_REFERENCE):
        guidance.append("limited_reference_block_depth:do_not_infer_site_depth_or_variant_absence")
    if not_assessed_total:
        guidance.append("listed_variants_not_assessed:do_not_report_as_variant_absent")
    if callset_scope == "variant_sites_only" and not_assessed_total:
        guidance.append("variant_sites_only_genome_source:use_callset_with_reference_blocks_for_reference_evidence")
        next_actions.append({"action": "parse_genome_source_with_reference_calls", "operation": "genomi.parse_source"})
    envelope_fields["next_actions"] = next_actions
    if any(finding["genotype"]["call_confidence"] != observed.CONFIDENT_CALL for finding in findings):
        guidance.append("unconfirmed_genotype:recommend_clinical_test_before_acting")
    if any(finding["clinvar"]["review_stars"] == 0 for finding in findings):
        guidance.append("clinvar_assertion_without_review_criteria:treat_as_unconfirmed_lead")
    if fits[PLOIDY_UNRESOLVED]:
        guidance.append("non_diploid_call:verify_copy_number_before_applying_two_copy_rule")
    if fits[SINGLE_COPY_BELOW_RULE]:
        guidance.append("carrier_variant_below_reporting_rule:report_as_carrier_not_as_secondary_finding")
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
            guidance=[scope_code, *guidance],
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


def _covered_by_rule(record: JsonObject, gene: str) -> bool:
    """Apply the same record-scoped rule to the release and to direct matches."""
    rule = acmg.GENES[gene]["reporting_rule"]
    if rule == acmg.HFE_C282Y_TWO_COPIES:
        return acmg.HFE_C282Y_RSID in observed.rsids(record)
    if observed.classification(record) != observed.PATHOGENIC:
        return False
    if rule == acmg.TRUNCATING_ONE_COPY:
        return (observed.consequence(record) or {}).get("class") == observed.LOSS_OF_FUNCTION
    return True


def listed_variants(evidence_db: Path, clinvar_build: str) -> dict[str, set[observed.Allele]]:
    """The ClinVar alleles each gene's reporting rule covers."""

    site_specific_genes = [
        gene for gene, definition in acmg.GENES.items() if definition["reporting_rule"] == acmg.HFE_C282Y_TWO_COPIES
    ]
    truncating_genes = [
        gene for gene, definition in acmg.GENES.items() if definition["reporting_rule"] == acmg.TRUNCATING_ONE_COPY
    ]
    listed: dict[str, set[observed.Allele]] = {}
    for genes, pathogenic_labelled_only in (
        ([gene for gene in acmg.GENES if gene not in site_specific_genes], True),
        (site_specific_genes, False),
    ):
        for record in clinvar_records.iter_clinvar_records_for_genes(
            evidence_db, genes, genome_build=clinvar_build, pathogenic_labelled_only=pathogenic_labelled_only,
            info_genes=truncating_genes if pathogenic_labelled_only else site_specific_genes,
        ):
            if _covered_by_rule(record, record["gene"]):
                listed.setdefault(record["gene"], set()).add(observed.clinvar_allele(record))
    return listed


def _finding(match: JsonObject, definition: JsonObject, genotype: JsonObject) -> JsonObject:
    identity = observed.variant_identity(match)
    finding: JsonObject = {
        "row_id": observed.row_id(identity),
        "gene": definition["gene"],
        "condition": definition["condition"],
        "inheritance": definition["inheritance"],
        "reporting_rule": definition["reporting_rule"],
        "variant": identity,
        "genotype": genotype,
        "clinvar": observed.clinvar_evidence(match["clinvar"]),
    }
    consequence = observed.consequence(match["clinvar"])
    if consequence:
        finding["consequence"] = consequence
    return finding


def _set_reporting_fit(gene_findings: list[JsonObject], rule: str) -> None:
    pair = sum(observed.diploid_heterozygote(row["genotype"]) for row in gene_findings) > 1
    for finding in gene_findings:
        genotype = finding["genotype"]
        if rule not in _TWO_COPY_RULES:
            fit = MEETS_REPORTING_RULE
        elif genotype["ploidy"] != 2:
            fit = PLOIDY_UNRESOLVED
        elif genotype["alt_allele_count"] == 2:
            fit = MEETS_REPORTING_RULE
        elif pair and rule == acmg.TWO_COPIES:
            fit = TWO_VARIANTS_PHASE_UNKNOWN
        else:
            fit = SINGLE_COPY_BELOW_RULE
        finding["acmg_reporting_fit"] = fit
        if fit == TWO_VARIANTS_PHASE_UNKNOWN:
            finding["phase"] = "unknown"


def _gene_screen_state(gene_findings: list[JsonObject], listed_count: int, not_assessed_count: int) -> str:
    if any(finding["acmg_reporting_fit"] in _REPORTABLE_FITS for finding in gene_findings):
        return GENE_REPORTABLE_OBSERVED
    if any(finding["acmg_reporting_fit"] == PLOIDY_UNRESOLVED for finding in gene_findings):
        return GENE_UNRESOLVED_OBSERVED
    if gene_findings:
        return GENE_CARRIER_OBSERVED
    if not listed_count:
        return GENE_NO_LISTED_VARIANTS
    if not_assessed_count == listed_count:
        return GENE_NOT_ASSESSED
    if not_assessed_count:
        return GENE_NONE_OBSERVED_PARTLY_ASSESSED
    return GENE_NONE_OBSERVED_ALL_ASSESSED
