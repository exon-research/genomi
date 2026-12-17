"""Research cutoffs are independent, declared by each operation and scoped to one call."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from genomi.active_genome_index.retained_assessment import assess_observations, criteria
from genomi.operations import OperationError, call_operation
from genomi.operations.registry.table import get_operation
from genomi.runtime.research_parameters import research_parameters
from tests.test_cftr_repeat_review import balanced, replay
from tests.test_retained_assessment import _panel, _point


SCREEN = "rare_variants.screen_secondary_findings"


def scoped(operation, **params):
    return research_parameters(get_operation(operation).input_schema["properties"], params)


def assess():
    point = _point(100)
    point.update(q20_depth=8, base_counts_forward_reverse={"C": [4, 4]})
    return assess_observations(("1", 100, "C", "T"), _panel(), [point], ploidy=2)


@pytest.mark.parametrize("operation", [SCREEN, "variant.resolve", "active_genome_index.classify_genotype_support"])
def test_independent_read_criteria(operation):
    with scoped(operation, min_read_depth=8):
        assert assess()["state"] == "reference_supported"
        assert criteria()["min_read_depth"] == 8
    with scoped(operation, min_read_depth=8, min_reference_pairs=7):
        assert assess()["reason"] == "insufficient_reference_pairs"
    with scoped(operation, min_read_depth=8, min_reads_per_direction=5):
        assert assess()["reason"] == "insufficient_bidirectional_support"
    assert assess()["reason"] == "insufficient_site_depth"


def test_overlapping_research_calls_and_failed_nested_call():
    barrier = Barrier(2)

    def run(depth):
        with scoped(SCREEN, min_read_depth=depth):
            barrier.wait(timeout=5)
            with pytest.raises(RuntimeError), scoped(SCREEN):
                assert criteria()["min_read_depth"] == 10
                raise RuntimeError
            return assess()["state"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, (8, 9))) == ["reference_supported", "insufficient_evidence"]


def test_repeat_minimum_applies_to_both_candidates():
    with scoped("active_genome_index.inspect_reads", min_pairs_per_tract=5):
        result = replay(balanced())
        assert result["criteria"]["min_pairs_per_tract"] == 5
        assert result["reason"] == "insufficient_pair_support"
    assert replay(balanced())["state"] == "candidate_pair"


@pytest.mark.parametrize("value", [False, 0, 256, "8", 8.1])
def test_invalid_limits_rejected_before_evidence_access(value):
    with pytest.raises(OperationError) as caught:
        call_operation(SCREEN, {"min_read_depth": value})
    assert caught.value.code == "invalid_params"
