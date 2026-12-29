"""A journal entry rests on Genomi evidence only through a call that returned evidence in this chat."""

from __future__ import annotations

import dataclasses
import re
import sqlite3
import time

import pytest

from genomi.operations import OperationError, call_operation
from genomi.operations.registry import table
from genomi.runtime.context import session_calls
from tests.test_multi_intake import vcf


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.setenv("GENOMI_SESSION_ID", "first-chat")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    return monkeypatch


def parse(name: str, nickname: str, rs42: str = "0/1") -> str:
    source = vcf(name, f"1 23 rs42 A G . PASS . GT:DP:GQ {rs42}:30:60", "1 99 rs7 C T . PASS . GT:DP:GQ 1/1:30:60")["path"]
    return call_operation("genomi.parse_source", {"source": source, "user_nickname": nickname})["active_genome_index"]["agi_id"]


def write(entry_type="observation", content="rs42 was read.", **fields):
    return call_operation("journal.append_entry", {"scope": "genome", "entry_type": entry_type, "content": content, **fields})


def refusal(**fields) -> str:
    with pytest.raises(OperationError) as raised:
        write(**fields)
    return raised.value.code


def returning(monkeypatch, name: str, result: dict) -> None:
    operation = table.get_operation(name)
    monkeypatch.setitem(table._OPERATION_BY_NAME, name, dataclasses.replace(operation, implementation=lambda params: dict(result)))


RS42 = {"operation": "variant.resolve", "params": {"rsid": "rs42"}}


@pytest.mark.parametrize("byte_limit", [650, 700])
def test_trimming_keeps_complete_recent_receipts_of_both_lengths(chat, byte_limit):
    scope = session_calls.AgiCallScope("fixture", "revision")
    chat.setattr(session_calls, "approved_call_scope", lambda: scope)
    # The half-file boundary lands on or inside a line preceding the final two receipts.
    chat.setattr(session_calls, "_MOST_BYTES", byte_limit)
    for number in range(4):
        session_calls.record_completed_call("variant.resolve", {"rsid": f"rs{number}"}, {}, agi=scope)
    session_calls.record_completed_call(**RS42, result={"rows": ["fixture"]}, agi=scope, clinvar_digest="a" * 64)
    record = session_calls._path(None)
    assert re.fullmatch(rb"[a-f0-9]{64} [a-f0-9]{64}\n(?:[a-f0-9]{64} ){2}a{64}\n", record.read_bytes())
    assert record.stat().st_mode & 0o777 == 0o600
    assert session_calls.latest_completed_call("variant.resolve", {"rsid": "rs3"}).clinvar_digest is None
    assert session_calls.latest_completed_call(**RS42).clinvar_digest == "a" * 64


def test_a_clinvar_receipt_requires_a_complete_digest_and_private_variant_lookup(chat):
    scope = session_calls.AgiCallScope("fixture", "revision")
    chat.setattr(session_calls, "approved_call_scope", lambda: scope)
    for operation, agi, digest in (
        ("variant.resolve", None, "a" * 64),
        ("variant.find_gene_variants", scope, "a" * 64),
        ("variant.resolve", scope, "a" * 64 + "\nextra"),
    ):
        session_calls.record_completed_call(operation, {}, {}, agi=agi, clinvar_digest=digest)
        receipt = session_calls.latest_completed_call(operation, {})
        assert receipt.agi == agi and receipt.clinvar_digest is None
    record = session_calls._path(None)
    assert re.fullmatch(rb"(?:[a-f0-9]{64} [a-f0-9]{64}\n){3}", record.read_bytes())
    query = session_calls.call_sha256(**RS42, agi=scope)
    with record.open("ab") as handle:
        handle.write(f"{query} {'a' * 64} invalid\n{query} {'b' * 64}".encode("ascii"))
    assert session_calls.latest_completed_call(**RS42) is None


def test_only_the_matched_call_supplies_the_sealed_clinvar_digest(chat):
    from genomi.capabilities.journal.journal import _store

    parse("fixture.vcf", "Owner")
    agi = session_calls.approved_call_scope()
    session_calls.record_completed_call(**RS42, result={}, agi=agi, clinvar_digest="a" * 64)
    assert refusal(evidence_links=[{**RS42, "clinvar_digest": "b" * 64}]) == "invalid_params"
    payload = {"clinvar_digest": "b" * 64}
    links = [{**RS42, "linked_payload": payload}, {"operation": "variant.resolve", "linked_payload": payload}]
    note = write(evidence_links=links, deduplication_key="review")["entry"]
    matched, = [link for link in note["evidence_links"] if link.get("input_digest")]
    assert matched["linked_payload"] == {**payload, "params": RS42["params"]}
    # A retry with the same result but no optional digest keeps the original record.
    session_calls.record_completed_call(**RS42, result={}, agi=agi)
    assert session_calls.latest_completed_call(**RS42).clinvar_digest is None
    assert write(evidence_links=links, deduplication_key="review")["already_recorded"]
    with _store._connect(_store.journal_db_path("genome")) as connection:
        rows = connection.execute("select link_id, clinvar_digest from journal_link_clinvar").fetchall()
        assert [tuple(row) for row in rows] == [(matched["link_id"], "a" * 64)]
        for statement in (
            "update journal_link_clinvar set clinvar_digest = 'changed'",
            "delete from journal_link_clinvar",
            "insert or replace into journal_link_clinvar select * from journal_link_clinvar",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="journal_records_are_append_only"):
                connection.execute(statement)


def test_a_call_backs_notes_about_the_genome_it_read_and_no_other(chat):
    parse("alice.vcf", "Alice")
    call_operation("variant.resolve", RS42["params"])
    link, = write(evidence_links=[RS42], decision_status="supported")["entry"]["evidence_links"]
    assert "host_supplied" not in link and "genome_not_read" not in link and len(link["output_digest"]) == 64

    parse("bob.vcf", "Bob", rs42="1/1")
    assert refusal(evidence_links=[RS42]) == "evidence_link_call_not_completed_in_this_session"
    call_operation("variant.resolve", RS42["params"])
    assert write(evidence_links=[RS42], decision_status="supported")["entry"]["decision_status"] == "supported"


def test_a_call_that_read_no_genome_is_linked_as_public_evidence(chat):
    parse("alice.vcf", "Alice")
    call_operation("active_genome_index.approve_access", {"approved_by_user": True, "read_targets": {"rsids": ["rs42"]}})
    withheld = {"operation": "variant.resolve", "params": {"rsid": "rs7"}}
    assert call_operation("variant.resolve", withheld["params"])["genome_not_read"]["reason"] == "outside_approved_read_targets"
    link, = write(content="rs7 was looked up in public sources.", evidence_links=[withheld])["entry"]["evidence_links"]
    assert link["genome_not_read"] is True
    # Public evidence may be kept in the workspace journal. Evidence read from a genome may not.
    project = {"scope": "project", "entry_type": "observation", "content": "rs7 public record."}
    assert call_operation("journal.append_entry", {**project, "evidence_links": [withheld]})["status"] == "completed"
    call_operation("variant.resolve", RS42["params"])
    with pytest.raises(OperationError) as raised:
        call_operation("journal.append_entry", {**project, "evidence_links": [RS42]})
    assert raised.value.code == "private_evidence_not_allowed"


@pytest.mark.parametrize("result", [
    {"status": "requires_score_import"},
    {"status": "out_of_scope_for_input"},
    {"status": "source_unavailable"},
    {"status": "partial", "evidence_envelope": {"finding_state": "not_assessed"}},
    {"status": "completed", "evidence_envelope": {"finding_state": "blocked_missing_library"}},
])
def test_a_call_that_returned_no_finding_backs_nothing(chat, result):
    parse("alice.vcf", "Alice")
    returning(chat, "variant.resolve", result)
    call_operation("variant.resolve", RS42["params"])
    assert refusal(evidence_links=[RS42]) == "evidence_link_call_not_completed_in_this_session"


def test_an_empty_finding_in_the_scope_consulted_is_evidence(chat):
    parse("alice.vcf", "Alice")
    returning(chat, "variant.resolve", {"evidence_envelope": {"finding_state": "not_observed_in_consulted_scope"}})
    call_operation("variant.resolve", RS42["params"])
    assert write(
        content="No record was returned for rs42 in the sources consulted.", evidence_links=[RS42], decision_status="supported"
    )["entry"]["decision_status"] == "supported"


@pytest.mark.parametrize("operation,params", [
    ("genomi.describe_context", {}),
    ("active_genome_index.summarize", {}),
    ("research.list_sources", {"target_type": "condition"}),
])
def test_an_operation_that_returns_no_evidence_is_kept_as_a_pointer(chat, operation, params):
    parse("alice.vcf", "Alice")
    call_operation(operation, params)
    link = {"operation": operation, "params": params}
    entry = write(content="Context was read.", evidence_links=[link])["entry"]
    assert entry["evidence_links"][0]["host_supplied"] is True and entry["decision_status"] == "unresolved"
    assert refusal(evidence_links=[link], decision_status="supported") == "supported_claim_without_genomi_evidence_or_citation"


def test_recording_a_call_never_changes_its_outcome(chat, tmp_path):
    parse("alice.vcf", "Alice")
    record = session_calls._path(None)
    returning(chat, "variant.resolve", {"rows": {1: "a", "b": 2}, "status": ["completed"]})
    assert call_operation("variant.resolve", RS42["params"])["rows"] == {1: "a", "b": 2}
    record.unlink(missing_ok=True)
    record.mkdir()
    assert call_operation("variant.resolve", RS42["params"])["status"] == ["completed"]
    record.rmdir()
    record.write_bytes(b"0" * 64 + b"\n")
    returning(chat, "variant.resolve", {"status": "completed"})
    call_operation("variant.resolve", RS42["params"])
    assert write(evidence_links=[RS42])["status"] == "completed"


def test_two_chats_whose_context_files_share_a_folder_keep_separate_records(chat, tmp_path):
    parse("alice.vcf", "Alice")
    chat.setenv("GENOMI_CONTEXT", str(tmp_path / "shared" / "one.json"))
    call_operation("variant.resolve", {"rsid": "rs429358"})
    chat.setenv("GENOMI_CONTEXT", str(tmp_path / "shared" / "two.json"))
    with pytest.raises(OperationError) as raised:
        call_operation("journal.append_entry", {
            "scope": "session", "entry_type": "observation", "content": "rs429358 was looked up.",
            "evidence_links": [{"operation": "variant.resolve", "params": {"rsid": "rs429358"}}],
        })
    assert raised.value.code == "evidence_link_call_not_completed_in_this_session"


def test_a_long_chain_of_notes_is_written_and_read_in_time_proportional_to_its_length(chat):
    parse("alice.vcf", "Alice")
    call_operation("variant.resolve", RS42["params"])
    first = write(evidence_links=[RS42])["entry"]["entry_id"]
    earlier = [first, first]
    started = time.monotonic()
    for step in range(60):
        # Each note rests on the two before it: the paths through the chain double with every note.
        note = write("summary", f"Reading {step} of rs42.", cited_entry_ids=sorted(set(earlier[-2:])))["entry"]["entry_id"]
        earlier.append(note)
    call_operation("journal.append_entry", {"entry_id": first, "content": "Depth was low.", "amendment_type": "correction"})
    last = call_operation("journal.search_entries", {"scope": "genome", "limit": 1, "text": "Reading 59"})["entries"][0]
    assert last["review_reasons"] == ["cited_entry_corrected"]
    assert time.monotonic() - started < 20


def test_repack_preserves_prior_notes_but_fresh_claims_require_a_new_private_call(chat, tmp_path):
    from tests.support.active_genome_index.migration_fixtures import registered_snapshot
    from tests.support.journal_links import ran

    first = registered_snapshot(tmp_path, version=12)
    link = ran("variant.resolve", rsid="rs20")
    original = write(content="rs20 was read.", evidence_links=[link], decision_status="supported")["entry"]
    public = ran("gwas.compare_variant_associations", phenotype="LDL cholesterol", variants=["rs7412"])
    revision = call_operation("active_genome_index.migrate", {"agi_snapshot_id": first["agi_snapshot_id"]})
    assert revision["migration"] == "migrated"
    assert refusal(evidence_links=[link]) == "evidence_link_call_not_completed_in_this_session"
    assert write(evidence_links=[public])["entry"]["evidence_links"][0]["genome_not_read"] is True
    call_operation(link["operation"], link["params"])
    current = write(content="rs20 was read again.", evidence_links=[link], decision_status="supported")["entry"]
    assert current["genome_snapshot"]["agi_snapshot_id"] == revision["agi_snapshot_id"]
    assert original["evidence_links"][0]["input_digest"] != current["evidence_links"][0]["input_digest"]


def test_failure_to_verify_a_private_pin_does_not_create_a_public_receipt(chat):
    parse("alice.vcf", "Alice")

    def unavailable():
        raise OSError("registry unavailable")

    with chat.context() as patch:
        patch.setattr(table, "approved_call_scope", unavailable)
        assert call_operation("variant.resolve", RS42["params"])
    assert refusal(evidence_links=[RS42]) == "evidence_link_call_not_completed_in_this_session"


def test_most_recent_eligible_identity_wins_when_a_call_switches_between_public_and_private(chat):
    parse("alice.vcf", "Alice")
    call_operation("variant.resolve", RS42["params"])
    private = write(evidence_links=[RS42])["entry"]["evidence_links"][0]
    call_operation("active_genome_index.approve_access", {"approved_by_user": True, "read_targets": {"rsids": ["rs7"]}})
    response = call_operation("variant.resolve", RS42["params"])
    assert response["genome_not_read"]["reason"] == "outside_approved_read_targets"
    project = {"scope": "project", "entry_type": "observation", "content": "Public record.", "evidence_links": [RS42]}
    public = call_operation("journal.append_entry", project)["entry"]["evidence_links"][0]
    assert public["genome_not_read"] is True
    assert public["input_digest"] != private["input_digest"]
    call_operation("active_genome_index.approve_access", {"approved_by_user": True})
    call_operation("variant.resolve", RS42["params"])
    assert write(evidence_links=[RS42])["entry"]["evidence_links"][0]["input_digest"] == private["input_digest"]
    with pytest.raises(OperationError) as error:
        call_operation("journal.append_entry", project)
    assert error.value.code == "private_evidence_not_allowed"


def test_a_later_attachment_keeps_its_revision_when_a_file_is_reverted(chat):
    first = parse("version.vcf", "Owner")
    note = write(content="Check the original reading.")["entry"]
    summary = write(entry_type="summary", content="Review the reading.", cited_entry_ids=[note["entry_id"]])["entry"]
    assert parse("version.vcf", "Owner", rs42="1/1") != first
    call_operation(RS42["operation"], RS42["params"])
    amended = call_operation("journal.append_entry", {"entry_id": note["entry_id"], "evidence_links": [RS42]})["entry"]
    assert amended["review_reasons"] == ["recorded_against_earlier_genome_snapshot"]

    assert parse("version.vcf", "Owner") == first
    entries = {e["entry_id"]: e for e in call_operation("journal.search_entries", {"scope": "genome"})["entries"]}
    original = entries[note["entry_id"]]
    assert original["genome_snapshot"]["is_current"]
    assert original["review_reasons"] == ["private_evidence_from_different_snapshot"]
    assert "cited_entry_private_evidence_from_different_snapshot" in entries[summary["entry_id"]]["review_reasons"]
    for target in (note, summary):
        assert refusal(entry_type="decision", decision_status="supported", cited_entry_ids=[target["entry_id"]]) == (
            "supported_claim_without_genomi_evidence_or_citation"
        )

    call_operation(RS42["operation"], RS42["params"])
    replacement = write(content="Checked the new delivery.", supersedes_entry_id=note["entry_id"],
                        decision_status="supported", evidence_links=[RS42])["entry"]
    assert write(entry_type="decision", decision_status="supported",
                 cited_entry_ids=[replacement["entry_id"]])["entry"]["decision_status"] == "supported"


def test_an_entry_pin_cannot_verify_its_unversioned_private_call(chat):
    from genomi.capabilities.journal.journal import _links
    from tests.support.journal_links import ran

    parse("case.vcf", "Owner")
    call_operation(RS42["operation"], RS42["params"])
    completed = _links._completed_call

    def without_revision(*args):
        receipt = completed(*args)
        receipt.pop("read_agi_snapshot_id")
        return receipt

    with chat.context() as previous:
        previous.setattr(_links, "_completed_call", without_revision)
        finding = write(evidence_links=[RS42], decision_status="supported")["entry"]
        brief = write(entry_type="summary", content="Review the first call.",
                      cited_entry_ids=[finding["entry_id"]])["entry"]
    report = write(entry_type="patient_report", content="I received a file.")["entry"]
    reviewed = ran("gwas.compare_variant_associations", phenotype="LDL cholesterol", variants=["rs7412"])
    public = write(content="The public data were reviewed.", evidence_links=[reviewed])["entry"]
    items = {e["entry_id"]: e for e in call_operation("journal.search_entries", {"scope": "genome"})["entries"]}
    original = items[finding["entry_id"]]
    assert original["genome_snapshot"]["is_current"]
    assert original["decision_status"] == "supported"
    assert original["evidence_links"] == finding["evidence_links"]
    assert original["review_reasons"] == ["private_evidence_snapshot_unverified"]
    assert items[brief["entry_id"]]["review_reasons"] == ["cited_entry_private_evidence_snapshot_unverified"]
    assert all("review_reasons" not in items[e["entry_id"]] for e in (report, public))
    for prior in (finding, brief):
        assert refusal(entry_type="decision", decision_status="supported", cited_entry_ids=[prior["entry_id"]]) == (
            "supported_claim_without_genomi_evidence_or_citation"
        )

    call_operation(RS42["operation"], RS42["params"])
    checked = write(content="Checked again.", evidence_links=[RS42])["entry"]
    assert "review_reasons" not in checked
    assert write(entry_type="decision", decision_status="supported",
                 cited_entry_ids=[checked["entry_id"]])["entry"]["decision_status"] == "supported"
