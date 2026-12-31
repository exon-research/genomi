"""Journal reads and writes must respect changes in approval."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from genomi.capabilities.journal.journal import _store
from genomi.operations import OperationError, call_operation
from tests.support.journal_links import ran
from tests.test_journal_completed_calls import chat as chat, parse


@pytest.mark.usefixtures("chat")
@pytest.mark.parametrize("amend", [False, True])
def test_queued_genome_write_is_bound_to_the_selected_notebook(monkeypatch, amend):
    from genomi.capabilities.journal.journal import _writing

    other = parse("two.vcf", "Other", "1/1")
    owner = parse("one.vcf", "Owner")
    first = call_operation("journal.append_entry", {
        "scope": "genome", "entry_type": "patient_report", "content": "Initial note.",
    })["entry"]["entry_id"]
    pending = {"scope": "genome", "content": "Pending note."}
    if amend:
        pending["entry_id"] = first
    else:
        pending["entry_type"] = "patient_report"
    open_notebook = _writing._connect

    def switch_before_open(path):
        call_operation("active_genome_index.approve_access", {"approved_by_user": True, "agi_id": other})
        return open_notebook(path)

    with monkeypatch.context() as waiting:
        waiting.setattr(_writing, "_connect", switch_before_open)
        with pytest.raises(OperationError) as exc:
            call_operation("journal.append_entry", pending)
        assert exc.value.code == "active_genome_index_snapshot_changed"

    assert call_operation("journal.search_entries", {"scope": "genome"})["entries"] == []
    call_operation("active_genome_index.approve_access", {"approved_by_user": True, "agi_id": owner})
    entry, = call_operation("journal.search_entries", {"scope": "genome"})["entries"]
    assert entry["entry_id"] == first
    assert entry["amendments"] == []
    saved = call_operation("journal.append_entry", pending)["entry"]
    assert (saved["amendments"][0] if amend else saved)["content"] == "Pending note."


@pytest.mark.usefixtures("chat")
def test_revoked_access_rolls_back_a_decision_supported_through_a_chain(monkeypatch):
    from genomi.capabilities.journal.journal import _writing

    owner = parse("source.vcf", "Owner")
    link = ran("variant.resolve", rsid="rs42")

    def record(kind, **fields):
        return call_operation("journal.append_entry", {
            "scope": "session", "entry_type": kind, "content": "Review of rs42.", **fields,
        })["entry"]

    prior = record("observation", evidence_links=[link])
    for _ in range(3):
        prior = record("summary", cited_entry_ids=[prior["entry_id"]])
    decision = {"decision_status": "supported", "cited_entry_ids": [prior["entry_id"]]}
    hydrate = _writing._hydrate_entry

    def revoke_during_write(*args, **kwargs):
        entry = hydrate(*args, **kwargs)
        call_operation("active_genome_index.revoke_access")
        return entry

    with monkeypatch.context() as pending:
        pending.setattr(_writing, "_hydrate_entry", revoke_during_write)
        with pytest.raises(OperationError) as exc:
            record("decision", **decision)
        assert exc.value.code == "active_genome_index_snapshot_changed"
    records = call_operation("journal.search_entries", {"scope": "session", "entry_type": "decision"})
    assert records["entries"] == []
    with pytest.raises(OperationError) as exc:
        record("decision", **decision)
    assert exc.value.code == "supported_claim_without_genomi_evidence_or_citation"
    call_operation("active_genome_index.approve_access", {"approved_by_user": True, "agi_id": owner})
    confirmed = record("decision", **decision)
    assert confirmed["decision_status"] == "supported"
    assert confirmed["cited_evidence_operations"] == ["variant.resolve"]


@pytest.mark.usefixtures("chat")
@pytest.mark.parametrize("change", ["revoke", "restrict", "switch"])
@pytest.mark.parametrize("operation", ["journal.search_entries", "journal.summarize", "journal.export_memory"])
def test_queued_read_does_not_disclose_evidence_after_approval_changes(monkeypatch, change, operation):
    other = parse("two.vcf", "Two", "1/1") if change == "switch" else None
    first = parse("one.vcf", "One")
    link = ran("active_genome_index.classify_genotype_support", "first-support")
    call_operation("journal.append_entry", {
        "scope": "session", "entry_type": "observation", "content": "First reading.",
        "evidence_links": [{**link, "source_url": "https://example.test/first"}],
    })
    params = {"scope": "session"}
    if operation == "journal.export_memory":
        params["include_private_evidence"] = True
    waiting = Event()
    open_store = _store.open_sealed_sqlite

    def open_when_available(*args, **kwargs):
        waiting.set()
        return open_store(*args, **kwargs)

    def change_approval():
        if change == "revoke":
            return call_operation("active_genome_index.revoke_access")
        selection = {"agi_id": other} if change == "switch" else {"read_targets": {"rsids": ["rs7"]}}
        return call_operation("active_genome_index.approve_access", {"approved_by_user": True, **selection})

    with ThreadPoolExecutor(max_workers=2) as workers:
        with _store._connect(_store.journal_db_path("session")):
            monkeypatch.setattr(_store, "open_sealed_sqlite", open_when_available)
            pending = workers.submit(call_operation, operation, params)
            assert waiting.wait(timeout=10)
            workers.submit(change_approval).result(timeout=10)
        try:
            result = pending.result(timeout=10)
        except OperationError as exc:
            assert exc.code in {"active_genome_index_approval_required", "active_genome_index_snapshot_changed"}
        else:
            if operation == "journal.search_entries":
                assert result["entries"][0]["evidence_links"][0].get("private_evidence_omitted") is True
            elif operation == "journal.summarize":
                assert result["summary"]["most_used_evidence_sources"] == []
            else:
                assert result["memories"][0]["metadata"]["evidence_links"] == []
                assert result["privacy"]["private_evidence_omitted_count"] == 1

    call_operation("active_genome_index.approve_access", {"approved_by_user": True, "agi_id": first})
    restored = call_operation(operation, params)
    if operation == "journal.search_entries":
        assert restored["entries"][0]["evidence_links"][0]["evidence_id"] == "first-support"
    elif operation == "journal.summarize":
        assert restored["summary"]["most_used_evidence_sources"][0]["source"] == "https://example.test/first"
    else:
        assert restored["memories"][0]["metadata"]["evidence_links"][0]["evidence_id"] == "first-support"
