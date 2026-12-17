"""Thresholds move technical coverage only when all invariant checks pass."""

from genomi.capabilities.rare_variants.gap_review import assess_gaps
from genomi.active_genome_index.reference_coverage import LIMITED_REFERENCE
from tests.test_cftr_repeat_review import balanced, replay
from tests.test_research_parameters import SCREEN, scoped


def test_cftr_paired_windows_are_held_constant():
    result = replay(balanced())
    comparison = result["sensitivity"]
    assert comparison["changes"] == ["strict"]
    default, relaxed, strict = comparison["profiles"]
    assert default["candidate_pair"] == relaxed["candidate_pair"] == result["candidate_pair"]
    assert strict["reason"] == "insufficient_pair_support"
    with scoped("active_genome_index.inspect_reads", min_pairs_per_tract=5):
        stronger = replay(balanced())
        assert stronger["state"] == "unresolved"
        assert stronger["sensitivity"] == comparison


def test_profile_changes_are_per_allele_and_respect_callset_conflict():
    eligible, blocked = ("1", 12, "A", "AG"), ("1", 12, "A", "AC")
    class Evidence:
        def site_depths(self, sites):
            assert sites == [("1", 12)]
            return []

        def retained_assessments(self, targets, *, compare):
            assert compare
            yes = dict(state="indel_reference_supported", reason="concordant_anchored_indel")
            no = dict(state="insufficient_evidence", reason="insufficient_site_depth")
            return {key: dict(yes, local_genotype="0/0", profile_outcomes={
                "default": yes, "relaxed": yes, "strict": no,
            }) for key in targets}

    rows = [dict(gene="TEST", chrom=c, pos=p, ref=r, alt=a,
                 not_assessed_reason=LIMITED_REFERENCE) for c, p, r, a in (eligible, blocked)]
    coverage = dict(assessed_variant_count=3, not_assessed_variant_count=2, consulted_sources=[])
    result = {"genes": [dict(coverage, gene="TEST")]}
    with scoped(SCREEN, compare_thresholds=True):
        assess_gaps(Evidence(), [{"member": 1, "rows": rows}], result, coverage,
                    {"TEST": {eligible, blocked}}, {eligible: LIMITED_REFERENCE, blocked: LIMITED_REFERENCE},
                    {blocked: {}}, same_build=True)
    assert coverage["technical_assessment"]["assessed_variant_count"] == 4
    assert coverage["assessed_variant_count"] == 3
    assert rows[1]["retained_assessment"] == dict(state="conflicting_evidence", reason="callset_conflict")
    assert [p["assessed_variant_count"] for p in result["sensitivity"]["profiles"]] == [4, 4, 3]
    assert {row["alt"] for row in result["sensitivity"]["changes"]} == {"AG", "AC"}
