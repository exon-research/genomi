"""Temporary ClinVar releases for source-to-capability checks."""
from __future__ import annotations

import gzip
from contextlib import contextmanager
from pathlib import Path

from genomi.runtime.libraries import registry as library_registry


# The source matrices have no records on chromosome X. Keep one listed
# target there so a sensitivity run cannot quietly count it as reference.
UNOBSERVED_GLA = (
    "X\t500\t910099\tC\tT\t.\t.\t"
    "ALLELEID=910099;CLNSIG=Pathogenic;CLNREVSTAT=criteria_provided,_single_submitter;"
    "CLNDN=Synthetic_condition;GENEINFO=GLA:2717"
)


def assert_unassessed_profiles(testcase, result, *, has_read_assessments=False):
    """A missing or conflicting observation must remain unresolved in every profile."""
    envelope = result["evidence_envelope"]
    coverage = envelope["coverage"]
    testcase.assertEqual(coverage["listed_clinvar_variant_count"], 1)
    testcase.assertEqual(coverage["assessed_variant_count"], 0)
    testcase.assertEqual(coverage["not_assessed_variant_count"], 1)
    testcase.assertFalse(envelope["negative_inference"]["allowed"])
    gene = next(row for row in result["genes"] if row["gene"] == "GLA")
    testcase.assertEqual(gene["screen_state"], "not_assessed")
    testcase.assertEqual(gene["not_assessed_variant_count"], 1)
    comparison = result["sensitivity"]
    testcase.assertEqual(comparison["state"], "compared" if has_read_assessments else "no_comparable_read_evidence")
    testcase.assertEqual(comparison["changes"], [])
    testcase.assertCountEqual([row["name"] for row in comparison["profiles"]], ["default", "relaxed", "strict"])
    for profile in comparison["profiles"]:
        testcase.assertEqual(profile["assessed_variant_count"], 0)
        testcase.assertEqual(profile["not_assessed_variant_count"], 1)


@contextmanager
def installed_clinvar_release(genomi_home: Path, release_text: str, *, file_date: str):
    """Install a ClinVar release as the clinvar-grch37 library for the enclosed calls only."""

    target = genomi_home / library_registry.get("clinvar-grch37").targets[0]
    target.parent.mkdir(parents=True, exist_ok=True)
    header, body = release_text.split("\n", 1)
    with gzip.open(target, "wt", encoding="utf-8") as handle:
        handle.write(f"{header}\n##fileDate={file_date}\n{body}")
    try:
        yield
    finally:
        target.unlink()
