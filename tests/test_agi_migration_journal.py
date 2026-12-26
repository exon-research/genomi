"""A journal outlives a single installation, its measurements and its completed calls."""

from pathlib import Path

import pytest

from genomi.operations import OperationError, call_operation
from genomi.runtime import context
from genomi.runtime.context import storage
from tests.support.active_genome_index.migration_fixtures import registered_snapshot
from tests.support.journal_links import ran


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "observations")
    monkeypatch.setenv("GENOMI_CONTEXT", "")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.chdir(tmp_path)


def migrate(run):
    return call_operation("active_genome_index.migrate", {"agi_snapshot_id": run["agi_snapshot_id"]})


def note(**params):
    return call_operation("journal.append_entry", {
        "scope": "genome", "entry_type": "observation", "decision_status": "supported",
        "content": "The assay reported signal for this allele.", **params,
    })["entry"]


def earlier_measurement(db):
    db.execute("update records set depth=55,genotype_quality=60 where pos=20")


def entries():
    rows = call_operation("journal.search_entries", {"scope": "genome"})["entries"]
    return {x["entry_id"]: x for x in rows}


@pytest.mark.parametrize("changed", [False, True])
def test_correction_requires_review_but_repack_preserves_standing(tmp_path, changed):
    run = registered_snapshot(tmp_path, version=12, edit=earlier_measurement if changed else None)
    link = ran("variant.resolve", rsid="rs20")
    old = note(evidence_links=[link])
    citing = note(entry_type="summary", content="Evidence from the earlier assay.", cited_entry_ids=[old["entry_id"]])
    result = migrate(run)
    assert result["migration"] == "migrated"
    assert result["verified"].get("revised_measurements", 0) == int(changed)
    by_id = entries()
    kept = by_id[old["entry_id"]]
    assert kept["genome_snapshot"] == {"agi_snapshot_id": run["agi_snapshot_id"], "is_current": not changed}
    assert kept["evidence_links"] == old["evidence_links"]
    assert kept["content"] == old["content"]
    if changed:
        assert "recorded_against_earlier_genome_snapshot" in kept["review_reasons"]
        assert "cited_entry_recorded_against_earlier_genome_snapshot" in by_id[citing["entry_id"]]["review_reasons"]
    summary = call_operation("journal.summarize", {"scope": "genome"})
    assert summary["entries_to_review_count"] == (2 if changed else 0)
    with pytest.raises(OperationError) as failure:
        note(evidence_links=[link])
    assert failure.value.code == "evidence_link_call_not_completed_in_this_session"
    call_operation("variant.resolve", link["params"])
    current = note(evidence_links=[link])
    assert current["genome_snapshot"] == {"agi_snapshot_id": result["agi_snapshot_id"], "is_current": True}
    assert current["evidence_links"][0]["input_digest"] != kept["evidence_links"][0]["input_digest"]


@pytest.mark.parametrize("failure", ["_save_registry_locked", "_save_context_at_path_locked"])
@pytest.mark.parametrize("changed", [False, True])
def test_recovery_preserves_published_revision_and_journal_standing(tmp_path, monkeypatch, failure, changed):
    old = registered_snapshot(tmp_path, version=12, edit=earlier_measurement if changed else None)
    observation = note(evidence_links=[ran("variant.resolve", rsid="rs20")])

    def interrupted(*args, **kwargs):
        raise OSError("write interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(storage, failure, interrupted)
        assert migrate(old)["reason"] == "agi_storage_unavailable"
        assert storage._authority_transaction_path(None).is_file()
    recovered = context.active_agi_record()
    assert recovered["agi_snapshot_id"] != old["agi_snapshot_id"]
    assert Path(recovered["agi_path"]).is_file()
    assert migrate(recovered)["migration"] == "already_current"
    assert len(context.load_registry()["agi_revisions"]) == 2
    kept = entries()[observation["entry_id"]]
    assert kept["genome_snapshot"]["is_current"] is not changed
    assert kept["entry_id"] == observation["entry_id"]


@pytest.mark.parametrize("scope", ["genome", "session"])
@pytest.mark.parametrize("changed", [False, True])
def test_new_decision_cannot_reuse_a_citation_after_its_measurements_change(tmp_path, scope, changed):
    old = registered_snapshot(tmp_path, version=12, edit=earlier_measurement if changed else None)
    seed = note(scope=scope, evidence_links=[ran("variant.resolve", rsid="rs20")])
    summary = note(scope=scope, entry_type="summary", content="First review.", cited_entry_ids=[seed["entry_id"]])
    assert migrate(old)["migration"] == "migrated"
    by_id = {x["entry_id"]: x for x in call_operation("journal.search_entries", {"scope": scope})["entries"]}
    for prior in (seed, summary):
        assert bool(by_id[prior["entry_id"]].get("review_reasons")) is changed
    request = dict(scope=scope, entry_type="decision", content="Consider follow-up.", cited_entry_ids=[summary["entry_id"]])
    if changed:
        with pytest.raises(OperationError) as failure:
            note(**request)
        assert failure.value.code == "supported_claim_without_genomi_evidence_or_citation"
    else:
        assert note(**request)["decision_status"] == "supported"


def test_session_evidence_cannot_authorize_decisions_without_its_genome(tmp_path):
    registered_snapshot(tmp_path, version=13)
    linked = note(scope="session", evidence_links=[ran("variant.resolve", rsid="rs20")])
    context.revoke_agi_access()
    prior, = call_operation("journal.search_entries", {"scope": "session"})["entries"]
    assert prior["review_reasons"] == ["private_evidence_unavailable"]
    assert prior["evidence_links"][0]["private_evidence_omitted"] is True
    with pytest.raises(OperationError) as failure:
        note(scope="session", entry_type="decision", cited_entry_ids=[linked["entry_id"]])
    assert failure.value.code == "supported_claim_without_genomi_evidence_or_citation"
