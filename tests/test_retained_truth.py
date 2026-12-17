"""Offline CI for public, BAM-derived observations and GIAB benchmark alleles."""

import json
from pathlib import Path

import pytest

from genomi.active_genome_index.retained_assessment import assess_observations

CASES = json.loads((Path(__file__).resolve().parents[1] / "evals/retained_truth/examples.json").read_text())


@pytest.mark.parametrize("sample,allele,panel,points,ploidy,truth,state", CASES)
def test_observed_public_alleles(sample, allele, panel, points, ploidy, truth, state):
    observed = assess_observations(tuple(allele), panel, points, ploidy=ploidy)
    assert observed["state"] == state, (sample, allele, truth)
    if state in ("reference_supported", "local_sequence_supported"):
        assert truth == "reference"


def test_excluded_mappings_can_hide_a_heterozygous_allele():
    (case,) = [row for row in CASES if row[1] == ["chr7", 117528429, "T", "C"]]
    _, allele, panel, points, ploidy, truth, _ = case
    assert truth == "alternate"
    assert panel["reference_pairs"] == 5
    assert points[0]["base_counts_forward_reverse"] == {"T": [8, 3]}
    assert points[0]["low_or_unknown_mapping_quality"] == 7
    observed = assess_observations(tuple(allele), panel, points, ploidy=ploidy)
    assert (observed["state"], observed["reason"]) == ("insufficient_evidence", "ambiguous_mapping")
