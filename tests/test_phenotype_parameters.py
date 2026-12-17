"""Controlled sensitivity tests for phenotype evidence and source selection."""

from unittest.mock import patch

import pytest

from genomi.capabilities.phenotype.risk.review_groups import _review_group_lane, _review_group_score
from genomi.operations import OperationError, call_operation
from genomi.operations.registry.table import get_operation
from genomi.runtime.research_parameters import research_parameters
from tests.test_phenotype import _write_gencc_file
from tests.test_targets import _candidate_row


def test_density_tier_and_primary_source_filter(tmp_path):
    names = {1: "Alpha", 2: "Beta", 3: "Gamma"}
    genes = _write_gencc_file(tmp_path, [
        (f"SGC-{i}", "GENE1", f"MONDO:{i:07d}", f"{names[i]} syndrome", f"OMIM:{i}", strength, "Autosomal dominant")
        for i, strength in enumerate(["Definitive", "Strong", "Strong"], 1)
    ])
    hpo = tmp_path / "phenotype.hpoa"
    rows = ["database_id\tdisease_name\tqualifier\thpo_id\treference\tevidence"]
    for i, count in enumerate([2, 3, 4], 1):
        rows.extend(f"OMIM:{i}\t{names[i]} syndrome\t\tHP:{j:07d}\tPMID:1\tPCS" for j in range(1, count+1))
    hpo.write_text("\n".join(rows) + "\n")
    args = dict(
        genes=["GENE1"], hpo_ids=["HP:0000001"], search_stored_research=False,
        gencc_file=str(genes), hpo_disease_file=str(hpo),
    )
    operation = "phenotype.compare_disease_evidence"
    baseline = call_operation(operation, args)
    assert baseline["discrimination"]["discrimination_required"] is False
    assert len(baseline["candidate_matrix"]) == 3
    tier = call_operation(operation, dict(args, hpo_density_margin=0.25, near_tie_limit=2))
    assert len(tier["discrimination"]["tier_candidates"]) == 2
    assert len(tier["candidate_matrix"]) == 3
    strict = call_operation(operation, dict(args, classifications=["Definitive"]))
    assert [x["candidate_id"] for x in strict["candidate_matrix"]] == ["Alpha syndrome"]
    with pytest.raises(OperationError):
        call_operation(operation, dict(args, classifications=["Disputed"]))


def test_weight_moves_rank_score_but_preserves_direct_source():
    text = "PNKP is associated with ataxia and microcephaly."
    args = dict(
        genes=["PNKP"], phenotypes=["ataxia", "microcephaly"], use_hpo_annotations=False,
        search_stored_research=False,
        source_records=[{
            "source_id": "orphanet", "source_type": "rare disease gene phenotype source",
            "source_title": "Orphanet PNKP disorder", "source_url": "https://example.test/pnkp",
            "finding": text, "verified_fields": {"genes": ["PNKP"], "phenotypes": ["ataxia", "microcephaly"]},
            "support_spans": [{"field": "gene", "value": "PNKP", "source_text": text}],
        }],
    )
    operation = "phenotype.compare_gene_hpo_evidence"
    first = call_operation(operation, args)["ranking"][0]
    second = call_operation(operation, dict(args, phenotype_overlap_weight=0.05))["ranking"][0]
    assert first["score"] == pytest.approx(0.79)
    assert second["score"] == pytest.approx(0.65)
    assert second["support"] == first["support"]


def test_loose_drug_context_does_not_imply_verified_target():
    args = dict(
        genes=["GENEA"], drug="aspirin", search_stored_research=False,
        source_records=[{"finding": "GENEA and aspirin", "source_type": "literature"}],
    )
    operation = "phenotype.compare_drug_target_evidence"
    nearby = call_operation(operation, args)["ranking"][0]
    mention = call_operation(operation, dict(args, min_context_tokens=2))["ranking"][0]
    assert nearby["score"] > mention["score"] > 0


def test_clinical_floor_uses_disease_source_stage():
    def fetch(url, query, variables):
        if "DiseaseSearch" in query:
            return {"data": {"search": {"hits": [{"id": "EFO_1", "name": "asthma"}]}}}
        if "drugAndClinicalCandidates" in query:
            return {"data": {"disease": {"name": "asthma", "drugAndClinicalCandidates": {
                "rows": [_candidate_row("trial", "PHASE_2", "GENEA")],
            }}}}
        return {"data": {"disease": {"associatedTargets": {"rows": []}}}}

    operation = "phenotype.retrieve_trait_gene_records"
    args = {"trait": "asthma"}
    with patch("genomi.capabilities.phenotype.gene_identification.trait_records._fetch_opentargets_graphql", fetch), \
         patch("genomi.capabilities.phenotype.targets.disease_targets._fetch_opentargets_graphql", fetch):
        assert call_operation(operation, args)["coverage"]["direct_record_count"] == 1
        stricter = call_operation(operation, dict(args, minimum_clinical_stage="PHASE_3"))
        assert stricter["coverage"]["direct_record_count"] == 0


def test_nearby_trait_matches_are_source_anchored():
    sizes = []

    def fetch(url, query, variables):
        if "DiseaseSearch" in query:
            return {"data": {"search": {"hits": [{"id": "EFO_1", "name": "late asthma"}]}}}
        if "drugAndClinicalCandidates" in query:
            return {"data": {"disease": {"drugAndClinicalCandidates": {"rows": []}}}}
        sizes.append(variables["size"])
        row = {"score": 0.72, "target": {"approvedSymbol": "GENEA"}}
        return {"data": {"disease": {"name": "late asthma", "associatedTargets": {"rows": [row]}}}}

    operation = "phenotype.retrieve_trait_gene_records"
    args = {"trait": "juvenile asthma"}
    with patch("genomi.capabilities.phenotype.gene_identification.trait_records._fetch_opentargets_graphql", fetch), \
         patch("genomi.capabilities.phenotype.targets.disease_targets._fetch_opentargets_graphql", fetch):
        assert call_operation(operation, args)["coverage_state"] == "in_scope_empty"
        result = call_operation(operation, dict(args, min_trait_tokens=1, min_trait_target_depth=80))
        assert result["coverage_state"] == "data_returned"
        assert result["gene_records"][0]["gene"] == "GENEA"
        exact = call_operation(operation, dict(args, nearby_trait_limit=0, min_trait_tokens=1))
        assert exact["coverage_state"] == "in_scope_empty"
    assert sizes == [100, 80]


def test_review_cost_changes_ordering_score_without_removing_required_gates():
    properties = get_operation("phenotype.plan_risk_investigation").input_schema["properties"]
    missing = {"population": {"required": True, "state": "missing"}}
    with research_parameters(properties, {"missing_gate_penalty": 0.1, "conflict_gate_penalty": 0.05}):
        for kind, expected in [("observed_condition", 0.78), ("uncertain_or_conflicting", 0.5)]:
            group = {"group_type": kind, "interpretation_gates": missing}
            assert _review_group_score(group, _review_group_lane(group)) == pytest.approx(expected)
            assert group["interpretation_gates"]["population"]["required"] is True
