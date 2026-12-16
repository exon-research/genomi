"""Supplement unassessed alleles without changing the strict clinical screen."""

from collections import Counter

from ...active_genome_index.read_review import review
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
