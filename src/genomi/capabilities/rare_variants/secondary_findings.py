"""Screen one genome against the ACMG secondary-findings gene list.

The screen tests allele and copy criteria against aggregate ClinVar assertions.
It does not adjudicate whether a condition, tissue or transcript matches the
policy. Each gene reports coverage and records needing separate review.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...evidence import envelope as _env
from ...evidence.genes import reported_genes
from ...active_genome_index.reference_coverage import LIMITED_MINIMUM, LIMITED_REFERENCE
from ...runtime.parameters.observations import BLOCK_DEPTH, DEPTH, GQ, GROUPS
from .assessability import allele_reasons, matched_genotypes
from . import acmg_secondary_findings as acmg
from . import observed_variants as observed
from . import secondary_scope

JsonObject = dict[str, Any]

CAPABILITY_ID = "rare-variants"
SCREEN_OPERATION = "rare_variants.screen_secondary_findings"
LIST_GENES_OPERATION = "rare_variants.list_secondary_findings_genes"

COPY_REQUIREMENT_MET = "copy_requirement_met"
TWO_VARIANTS_PHASE_UNKNOWN = "two_variants_in_gene_phase_unknown"
SINGLE_COPY_BELOW_RULE = "single_copy_below_requirement"
PLOIDY_UNRESOLVED = "copy_requirement_unresolved_for_ploidy"
_REVIEW_FITS = {COPY_REQUIREMENT_MET, TWO_VARIANTS_PHASE_UNKNOWN}

GENE_CANDIDATE_OBSERVED = "listed_variant_observed"
GENE_SINGLE_COPY_OBSERVED = "single_copy_observed_below_requirement"
GENE_UNRESOLVED_OBSERVED = "listed_variant_observed_copy_fit_unresolved"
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

    build, matches, pending = secondary_scope.partition_matches(matches_path)
    clinvar_build = str(build or release["genome_build"] or genome_build)
    inventory = secondary_scope.inventory(evidence_db, clinvar_build)
    listed = inventory.listed
    listed_alleles = set().union(*listed.values())
    # Only the sample observation is shared between genes at the same allele.
    samples = {
        allele: match for (gene, allele), match in sorted(matches.items()) if allele in listed.get(gene, ())
    }
    genotypes = matched_genotypes(
        reader, {**{allele: match for (_, allele, _), match in sorted(pending.items())}, **samples}
    )
    pending_records = [
        secondary_scope.pending_record(match, gene, genotypes[allele])
        for (gene, allele, _), match in sorted(pending.items())
    ]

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
        by_identity: dict[tuple[str, str], list[JsonObject]] = defaultdict(list)
        not_assessed: Counter[str] = Counter()
        for allele in sorted(listed.get(gene, ())):
            # An allele join alone cannot settle contradictory or weak calls.
            # Apply the site assessment before counting either copy of a pair.
            reason = reasons[allele]
            if match := matches.get((gene, allele)):
                finding = _finding(match, definition, genotypes[allele])
                names = reported_genes(match["clinvar"]["gene_info"])
                finding["clinvar"]["reported_genes"] = [g.evidence() for g in names]
                if reason:
                    finding["genotype"] = {
                        key: value for key, value in genotypes[allele].items()
                        if key not in {"issue", "alt_allele_count", "ploidy"}
                    }
                    finding["genotype"].update(call_confidence=observed.UNRESOLVED_CALL, zygosity="unresolved")
                    unresolved.append({**finding, "reason": reason})
                else:
                    gene_findings.append(finding)
                    # Each eligible record resolves to one GeneID or an unambiguous symbol.
                    # A shared label cannot establish a pair across incompatible identifiers.
                    identity = next((g.identity for g in names if g.ncbi_gene_id), names[0].identity)
                    by_identity[identity].append(finding)
            if reason:
                not_assessed[reason] += 1
        for group in by_identity.values():
            _set_copy_fit(group, definition["reporting_rule"])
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
        if withheld := inventory.withheld.get(gene):
            gene_row["withheld_clinvar_variant_count"] = len(withheld)
            gene_row["withheld_reasons"] = dict(Counter(reason for group in withheld.values() for reason in sorted(group)))
            if not listed_count:
                gene_row["screen_state"] = "screen_eligibility_unresolved"
            elif gene_row["screen_state"] == GENE_NONE_OBSERVED_ALL_ASSESSED:
                gene_row["screen_state"] = "none_observed_in_assessed_subset_with_unresolved_records"
        if not_assessed:
            gene_row["not_assessed_reasons"] = dict(not_assessed)
        if gene_findings:
            gene_row["observed_variant_row_ids"] = [finding["row_id"] for finding in gene_findings]
        genes.append(gene_row)

    state_counts = Counter(gene["screen_state"] for gene in genes)
    listed_total = sum(gene["listed_clinvar_variant_count"] for gene in genes)
    assessed_total = sum(gene["assessed_variant_count"] for gene in genes)
    not_assessed_total = listed_total - assessed_total
    withheld_total = sum(len(items) for items in inventory.withheld.values())
    fits = Counter(finding["screen_copy_fit"] for finding in findings)
    candidates = sum(fits[fit] for fit in _REVIEW_FITS)
    result: JsonObject = {
        "capability": CAPABILITY_ID,
        "status": "completed",
        "coverage_state": "data_returned" if findings or unresolved or pending_records else "in_scope_empty",
        "genome_build": genome_build,
        "secondary_findings_list": {**acmg.LIST_SOURCE, "gene_count": len(acmg.GENES)},
        "findings": findings,
        "genes": genes,
        "not_covered_by_screen": list(acmg.NOT_COVERED_BY_SCREEN),
    }
    if unresolved:
        result["unresolved_matches"] = unresolved
    if pending_records:
        result["unassigned_matches"] = pending_records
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
    if withheld_total:
        coverage["withheld_gene_allele_count"] = withheld_total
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
            "variants_meeting_copy_requirement": fits[COPY_REQUIREMENT_MET],
            "variants_in_unphased_pairs": fits[TWO_VARIANTS_PHASE_UNKNOWN],
            "single_copy_variants_below_requirement": fits[SINGLE_COPY_BELOW_RULE],
            "variants_with_unresolved_copy_requirement": fits[PLOIDY_UNRESOLVED],
        },
    }
    guidance = []
    if withheld_total or pending_records:
        guidance.append("unassigned_clinvar_records:review_separately_from_screen_coverage")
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
        guidance.append("single_copy_below_requirement:report_the_observed_allele_only")
    scope_code = "screen_scope:report_what_the_screen_does_not_cover"
    if candidates:
        result["evidence_envelope"] = _env.evidence_present(
            answer_readiness=_env.NEEDS_CLINICAL_CONFIRMATION,
            guidance=[
                "listed_variant_observed:recommend_clinical_confirmation_before_acting",
                *(
                    ["two_variants_in_one_gene_phase_unknown:do_not_state_both_gene_copies_affected"]
                    if any(finding["screen_copy_fit"] == TWO_VARIANTS_PHASE_UNKNOWN for finding in findings)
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
    elif pending_records:
        result["evidence_envelope"] = _env.not_assessed(
            reason="matched records require separate review before gene or copy criteria can be applied",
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


def _finding(match: JsonObject, definition: JsonObject, genotype: JsonObject) -> JsonObject:
    identity = observed.variant_identity(match)
    finding: JsonObject = {
        "row_id": f"{definition['gene']}:{observed.row_id(identity)}",
        "gene": definition["gene"],
        "list_condition": definition["condition"],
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


def _set_copy_fit(gene_findings: list[JsonObject], rule: str) -> None:
    pair = sum(observed.diploid_heterozygote(row["genotype"]) for row in gene_findings) > 1
    for finding in gene_findings:
        genotype = finding["genotype"]
        if rule not in _TWO_COPY_RULES:
            fit = COPY_REQUIREMENT_MET
        elif genotype["ploidy"] != 2:
            fit = PLOIDY_UNRESOLVED
        elif genotype["alt_allele_count"] == 2:
            fit = COPY_REQUIREMENT_MET
        elif pair and rule == acmg.TWO_COPIES:
            fit = TWO_VARIANTS_PHASE_UNKNOWN
        else:
            fit = SINGLE_COPY_BELOW_RULE
        finding["screen_copy_fit"] = fit
        if fit == TWO_VARIANTS_PHASE_UNKNOWN:
            finding["phase"] = "unknown"


def _gene_screen_state(gene_findings: list[JsonObject], listed_count: int, not_assessed_count: int) -> str:
    if any(finding["screen_copy_fit"] in _REVIEW_FITS for finding in gene_findings):
        return GENE_CANDIDATE_OBSERVED
    if any(finding["screen_copy_fit"] == PLOIDY_UNRESOLVED for finding in gene_findings):
        return GENE_UNRESOLVED_OBSERVED
    if gene_findings:
        return GENE_SINGLE_COPY_OBSERVED
    if not listed_count:
        return GENE_NO_LISTED_VARIANTS
    if not_assessed_count == listed_count:
        return GENE_NOT_ASSESSED
    if not_assessed_count:
        return GENE_NONE_OBSERVED_PARTLY_ASSESSED
    return GENE_NONE_OBSERVED_ALL_ASSESSED
