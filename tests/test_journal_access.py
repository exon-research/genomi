"""A queued journal read must respect a change in approval before the notebook opens."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from genomi.capabilities.journal.journal import _store
from genomi.operations import OperationError, call_operation
from tests.support.journal_links import ran
from tests.test_journal_completed_calls import chat as chat, parse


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
