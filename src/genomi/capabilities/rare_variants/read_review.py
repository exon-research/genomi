"""Supplement unassessed alleles without changing the strict clinical screen."""

from collections import Counter

from ...active_genome_index.read_review import review
from ...active_genome_index.reference_coverage import LIMITED_REFERENCE
from ...active_genome_index.retained_assessment import criteria
from ...active_genome_index.source_intake.reference import installed_reference_fasta


def supplement(reader, pair, listed, reasons, build, clinvar_build):
    targets = sorted(a for a, reason in reasons.items() if reason)
    if not targets:
        return {"status": "no_unassessed_alleles", "candidate_count": 0}
    if build != clinvar_build or build != reader.genome_build:
        raise ValueError("review_build_mismatch")
    dependency = installed_reference_fasta(
        build, operation="rare_variants.screen_secondary_findings",
        intent="check sequence uniqueness for unassessed variants",
    )
    if dependency["status"] != "installed":
        return dependency
    report, results = review(reader, targets, pair, dependency["reference_fasta"])
    return _format(report, results, listed, reasons)


def retained(reader, listed, reasons, build, clinvar_build):
    if build != clinvar_build or reader.genome_build != build:
        return []
    targets = {a for a, reason in reasons.items() if reason}
    reviews = []
    for panel, results in reader.read_panels(targets):
        missing = len(targets - results.keys())
        report = {k: panel[k] for k in ("member", "mate", "method", "library", "flank_bases",
                  "max_allele_bases", "min_allele_and_boundary_phred", "read_pair_count", "identity_check")}
        report.update(agi_snapshot_id=reader.verified_snapshot_id, unretained_target_count=missing)
        reviews.append(_format(report, results, listed, reasons))
    return reviews


def technical_assessment(reader, reviews, genes, coverage, matched):
    """Count each gene/allele once. Keep the callset denominator independently auditable."""
    if len(reviews) != 1 or "member" not in reviews[0]:
        return False
    rows = reviews[0]["rows"]
    targets = [(r["chrom"], r["pos"], r["ref"], r["alt"]) for r in rows]
    evidence = reader.retained_assessments(targets)
    if not evidence:
        return False
    counters = {gene["gene"]: Counter() for gene in genes}
    for row, allele in zip(rows, targets, strict=True):
        if allele not in evidence:
            continue
        assessment = evidence[allele]
        if (assessment["state"] in {"reference_supported", "local_sequence_supported"}
                and (row["not_assessed_reason"] != LIMITED_REFERENCE or allele in matched)):
            assessment = dict(assessment, state="conflicting_evidence", reason="callset_conflict")
        row["retained_assessment"] = assessment
        counters[row["gene"]][assessment["state"]] += 1

    def summarize(entry, counts):
        supported = counts["reference_supported"]
        entry["technical_assessment"] = {
            "assessed_variant_count": entry["assessed_variant_count"] + supported,
            "not_assessed_variant_count": entry["not_assessed_variant_count"] - supported,
            "state_counts": dict(counts),
        }

    for gene in genes:
        if counts := counters[gene["gene"]]:
            summarize(gene, counts)
    summarize(coverage, sum(counters.values(), Counter()))
    coverage["technical_assessment"]["criteria"] = criteria()
    coverage["consulted_sources"].append("agi_genome_tracks")
    return True


def _format(report, results, listed, reasons):
    rows = []
    for gene, group in sorted(listed.items()):
        for allele in sorted(group.intersection(results)):
            chrom, pos, ref, alt = allele
            rows.append(dict(gene=gene, chrom=chrom, pos=pos, ref=ref, alt=alt,
                             not_assessed_reason=reasons[allele], **results[allele]))
    return {
        **report, "status": "completed", "candidate_count": len(results),
        "distinct_start_count": len({a[:2] for a in results}),
        "state_counts": dict(Counter(x["state"] for x in results.values())),
        "rows": rows,
    }
