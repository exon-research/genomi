"""Compare the same unresolved allele keys on a single immutable evidence snapshot."""

from collections import Counter, defaultdict

from ...active_genome_index.reference_coverage import LIMITED_REFERENCE
from ...active_genome_index.retained_assessment import MAX_LENGTH, criteria
from ...runtime.parameters.observations import COMPARE, READ_DEPTH
from ...runtime.parameters.sensitivity import READ_PROFILES

_SUPPORTED = {"reference_supported", "indel_reference_supported"}


def _checked(assessment, conflict):
    if conflict and assessment["state"] in _SUPPORTED | {"local_sequence_supported"}:
        return {**{k: v for k, v in assessment.items() if k != "local_genotype"},
                "state": "conflicting_evidence", "reason": "callset_conflict"}
    return assessment


def _counts(entry, states):
    extra = sum(states[key] for key in _SUPPORTED)
    return {
        "assessed_variant_count": entry["assessed_variant_count"] + extra,
        "not_assessed_variant_count": entry["not_assessed_variant_count"] - extra,
        "state_counts": dict(states),
    }


def _profiles(entries, genes, coverage, comparable):
    comparisons = []
    for name, thresholds in READ_PROFILES.items():
        groups = defaultdict(Counter)
        for row, outcomes in entries:
            groups[row["gene"]][outcomes[name]["state"]] += 1
        total = sum(groups.values(), Counter())
        comparisons.append(dict(
            name=name, thresholds=dict(thresholds), **_counts(coverage, total),
            genes=[dict(gene=g["gene"], **_counts(g, groups[g["gene"]]))
                   for g in genes],
        ))
    changes = []
    for row, outcomes in entries:
        if len({v["state"] for v in outcomes.values()}) > 1:
            key = {k: row[k] for k in ("gene", "chrom", "pos", "ref", "alt")}
            changes.append(dict(**key, outcomes=outcomes))
    return dict(state="compared" if comparable else "no_comparable_read_evidence",
                profiles=comparisons, changes=changes)


def _long_deletions(reader, result, listed, reasons, evidence, coverage):
    missing = [a for a, reason in reasons.items()
               if reason and len(a[2]) > MAX_LENGTH and len(a[3]) < len(a[2])
               and "long_deletion" not in evidence.get(a, {})]
    extra = reader.long_deletion_assessments(missing) if missing else {}
    rows = []
    for gene, group in sorted(listed.items()):
        for allele in sorted(group):
            review = extra.get(allele) or evidence.get(allele)
            if not review or "long_deletion" not in review:
                continue
            chrom, pos, ref, alt = allele
            row = dict(gene=gene, chrom=chrom, pos=pos, ref_length=len(ref), alt=alt,
                       not_assessed_reason=reasons[allele],
                       **review["long_deletion"])
            if allele in extra:
                row["observations"] = {k: v for k, v in review.items() if k != "long_deletion"}
            rows.append(row)
    if rows:
        result["structural_review"] = {"rows": rows}
        coverage["long_deletion_states"] = dict(Counter(r["state"] for r in rows))
        coverage["consulted_sources"].append("agi_structural_observations")


def assess_gaps(reader, reviews, result, coverage, listed, reasons, matched, *, same_build):
    genes = result["genes"]
    rows = reviews[0]["rows"] if len(reviews) == 1 and "member" in reviews[0] else []
    targets = [(r["chrom"], r["pos"], r["ref"], r["alt"]) for r in rows]
    compare = COMPARE.value()
    evidence = reader.retained_assessments(targets, compare=compare) if targets else {}
    groups = defaultdict(Counter)
    entries = []
    comparable = False
    for row, allele in zip(rows, targets, strict=True):
        if allele not in evidence:
            continue
        assessment = evidence[allele].copy()
        outcomes = assessment.pop("profile_outcomes", None)
        conflict = row["not_assessed_reason"] != LIMITED_REFERENCE or allele in matched
        assessment = _checked(assessment, conflict)
        row["retained_assessment"] = assessment
        groups[row["gene"]][assessment["state"]] += 1
        if compare:
            comparable |= bool(outcomes)
            # Specialized reviews are unchanged by the three short-read presets.
            if not outcomes:
                fixed = {k: assessment[k] for k in ("state", "reason")}
                outcomes = dict.fromkeys(READ_PROFILES, fixed)
            entries.append((row, {k: _checked(v, conflict) for k, v in outcomes.items()}))
    if compare:
        result["sensitivity"] = _profiles(entries, genes, coverage, comparable)
    if same_build:
        _long_deletions(reader, result, listed, reasons, evidence, coverage)
        _depth_review(reader, result, reasons, coverage)
    if not groups:
        return False
    for gene in genes:
        if states := groups.get(gene["gene"]):
            gene["technical_assessment"] = _counts(gene, states)
    coverage["technical_assessment"] = dict(_counts(coverage, sum(groups.values(), Counter())),
                                             criteria=criteria())
    if "agi_genome_tracks" not in coverage["consulted_sources"]:
        coverage["consulted_sources"].append("agi_genome_tracks")
    return True


def _depth_review(reader, result, reasons, coverage):
    # Each anchor votes once even when multiple ALT alleles share it.
    sites = sorted({a[:2] for a, reason in reasons.items() if reason == LIMITED_REFERENCE})
    if not sites:
        return
    measurements = reader.site_depths(sites)
    summary = {"requested_sites": len(sites), "observed_sites": len(measurements),
               "min_read_depth": READ_DEPTH.value()}
    coverage["site_depth"] = summary
    if not measurements:
        return
    source = "agi_fragment_depth" if "fragment_depth" in measurements[0] else "agi_genome_tracks"
    if source not in coverage["consulted_sources"]:
        coverage["consulted_sources"].append(source)
    summary["states"] = dict(Counter(row["state"] for row in measurements))
    result["site_depths"] = measurements
