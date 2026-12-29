"""A genome's journal travels with an encrypted index transfer and continues on the receiver."""

import hashlib
import json
import sqlite3
from pathlib import Path

import pyrage

import pytest

from genomi.operations import OperationError, call_operation
from genomi.runtime import context
from tests.test_agi_transfer import device as device, _export, _invoke, _parse, _restore
from tests.test_multi_intake import vcf
from tests.support.journal_links import ran


def _write(entry_type, content, **fields):
    written = call_operation("journal.append_entry", {"scope": "genome", "entry_type": entry_type, "content": content, **fields})
    return written["entry"]


def _investigation():
    report = _write("patient_report", "Ferritin 640 ug/L on two tests.")
    finding = _write(
        "observation",
        "Heterozygous at rs42.",
        created_by="iron_reviewer",
        evidence_links=[ran("active_genome_index.classify_genotype_support", "support-rs42")],
    )
    brief = _write("summary", "One supported genotype.", cited_entry_ids=[finding["entry_id"]])
    return report, finding, brief


def test_what_another_computer_recorded_is_kept_as_its_pointer(device):
    original = _parse()
    device("muse")
    muse = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    call = ran("active_genome_index.classify_genotype_support", rsid="rs42")
    finding = _write("observation", "Heterozygous at rs42.", evidence_links=[call])
    decision = _write("decision", "rs42 is the lead.", decision_status="supported", cited_entry_ids=[finding["entry_id"]])
    recorded, = finding["evidence_links"]
    assert "host_supplied" not in recorded and "review_reasons" not in decision
    sent = _export(original, muse, Path("outbound.agi.age"))

    device("muse", "receive")
    _restore_with_journal(Path("outbound.agi.age"), sent, "Muse owner")
    carried = {entry["entry_id"]: entry for entry in _genome_entries()}
    link, = carried[finding["entry_id"]]["evidence_links"]
    # This computer completed none of the calls, so the link is a pointer and lends no support here.
    assert link["host_supplied"] is True and "output_digest" not in link
    assert link["linked_payload"]["recorded_on_another_computer"] == {
        "input_digest": recorded["input_digest"], "output_digest": recorded["output_digest"],
    }
    assert carried[decision["entry_id"]]["decision_status"] == "supported"
    assert carried[decision["entry_id"]]["review_reasons"] == ["supported_on_evidence_not_recorded_on_this_computer"]
    claim = {"scope": "genome", "entry_type": "decision", "content": "rs42 stays the lead.", "decision_status": "supported",
             "cited_entry_ids": [finding["entry_id"]]}
    with pytest.raises(OperationError) as refused:
        call_operation("journal.append_entry", claim)
    assert refused.value.code == "supported_claim_without_genomi_evidence_or_citation"

    # Once the call is completed here and linked to the carried finding, it supports what rests on it.
    again = ran("active_genome_index.classify_genotype_support", rsid="rs42")
    call_operation("journal.append_entry", {"entry_id": finding["entry_id"], "evidence_links": [again]})
    assert "review_reasons" not in {entry["entry_id"]: entry for entry in _genome_entries()}[decision["entry_id"]]
    assert call_operation("journal.append_entry", claim)["entry"]["decision_status"] == "supported"


def _restore_with_journal(package, sent, nickname, **overrides):
    journal = package.with_name(sent["journal_file_name"])
    return _restore(package, sent["sha256"], nickname,
                    **{"journal": str(journal), "journal_sha256": sent["journal_sha256"], **overrides})


def _genome_entries():
    return call_operation("journal.search_entries", {"scope": "genome"})["entries"]


def test_journal_follows_the_genome_to_the_receiver_and_back(device):
    original = _parse()
    desktop = _invoke("prepare_transfer")["recipient"]
    device("muse")
    muse = _invoke("prepare_transfer")["recipient"]

    device("desktop")
    report, finding, brief = _investigation()
    package = Path("outbound.agi.age")
    sent = _export(original, muse, package)
    sealed = Path("outbound.journal.age")
    assert sent["journal_entry_count"] == 3
    assert sent["journal_file_name"] == "outbound.journal.age"
    assert sent["journal_sha256"] == hashlib.sha256(sealed.read_bytes()).hexdigest()
    assert sent["journal_size_bytes"] == sealed.stat().st_size
    assert sealed.stat().st_mode & 0o777 == 0o600

    device("muse", "receive")
    received = _restore_with_journal(package, sent, "Muse owner")
    assert received["journal_entry_count"] == 3
    assert received["journal_entries_added"] == 3
    assert received["agi_id"] != original["agi_id"]
    carried = {entry["entry_id"]: entry for entry in _genome_entries()}
    assert set(carried) == {report["entry_id"], finding["entry_id"], brief["entry_id"]}
    for before in (report, finding, brief):
        after = carried[before["entry_id"]]
        assert {key: after[key] for key in ("entry_type", "content", "created_by", "created_at", "decision_status")} == {
            key: before[key] for key in ("entry_type", "content", "created_by", "created_at", "decision_status")
        }
        # The copied index holds the same records, so entries written against the sender's snapshot stay current.
        assert after["genome_snapshot"] == {"agi_snapshot_id": original["agi_snapshot_id"], "is_current": True}
        assert "review_reasons" not in after
    assert carried[finding["entry_id"]]["evidence_links"][0]["evidence_id"] == "support-rs42"
    assert [cited["entry_id"] for cited in carried[brief["entry_id"]]["cited_entries"]] == [finding["entry_id"]]

    # Restoring the same transfer again adds nothing.
    assert _restore_with_journal(package, sent, "Muse owner")["journal_entries_added"] == 0
    assert len(_genome_entries()) == 3

    # The investigation continues on the receiver and returns with the index.
    call_operation("journal.append_entry", {
        "entry_id": finding["entry_id"], "content": "Depth is below the review threshold.", "amendment_type": "correction",
    })
    follow_up = _write("unresolved_question", "Repeat the genotype on a second platform?")
    revision = {"cited_entry_ids": [finding["entry_id"]], "supersedes_entry_id": brief["entry_id"],
                "deduplication_key": "brief/2"}
    revised = _write("summary", "The genotype needs repeating before it is used.", **revision)
    remote = context.active_accessible_agi_record()
    back = Path("return.agi.age")
    returned = _export(remote, desktop, back)
    assert returned["journal_entry_count"] == 5

    device("desktop", "receive")
    restored = _restore_with_journal(back, returned, "Desktop owner")
    assert restored["journal_entry_count"] == 5
    assert restored["journal_entries_added"] == 5
    home = {entry["entry_id"]: entry for entry in _genome_entries()}
    assert set(home) == {
        report["entry_id"], finding["entry_id"], brief["entry_id"], follow_up["entry_id"], revised["entry_id"],
    }
    assert all(entry["genome_snapshot"]["is_current"] for entry in home.values())
    assert [amendment["content"] for amendment in home[finding["entry_id"]]["amendments"]] == [
        "Depth is below the review threshold."
    ]
    # Versions and exactly-once keys arrive with the entries.
    assert home[brief["entry_id"]]["superseded_by"] == revised["entry_id"]
    assert home[revised["entry_id"]]["version"] == 2
    assert home[revised["entry_id"]]["review_reasons"] == ["cited_entry_corrected"]
    repeated = call_operation("journal.append_entry", {
        "scope": "genome", "entry_type": "summary", "content": "The genotype needs repeating before it is used.", **revision,
    })
    assert repeated["already_recorded"] is True
    assert repeated["entry"]["entry_id"] == revised["entry_id"]


def test_notes_written_on_the_receiver_stay_when_a_newer_copy_replaces_its_index(device):
    original = _parse()
    desktop = _invoke("prepare_transfer")["recipient"]
    device("muse")
    muse = _invoke("prepare_transfer")["recipient"]

    device("desktop")
    brief = _write("summary", "First brief.", decision_status="supported", evidence_links=[ran("variant.resolve", "resolved-variant")])
    first = _export(original, muse, Path("one.agi.age"))
    device("muse", "receive")
    _restore_with_journal(Path("one.agi.age"), first, "Muse owner")
    on_muse = _write("patient_report", "Reported on Muse: ferritin 640 ug/L.")
    muse_brief = _write("summary", "Brief revised on Muse.", supersedes_entry_id=brief["entry_id"])
    replaced = context.active_accessible_agi_record()

    device("desktop")
    plan = _write("plan", "Plan written on the desktop.")
    desktop_brief = _write("summary", "Brief revised on the desktop.", supersedes_entry_id=brief["entry_id"])
    second = _export(original, muse, Path("two.agi.age"))

    device("muse", "receive")
    restored = _restore_with_journal(
        Path("two.agi.age"), second, "Muse owner",
        replace_agi_snapshot_id=replaced["agi_snapshot_id"], overwrite_index_confirmed_by_user=True,
    )
    assert restored["previous_agi_id"] == replaced["agi_id"]
    assert restored["journal_entries_added"] == 3
    assert restored["journal_entries_kept_from_replaced_index"] == 2
    entries = {entry["entry_id"]: entry for entry in _genome_entries()}
    assert set(entries) == {
        brief["entry_id"], plan["entry_id"], desktop_brief["entry_id"], on_muse["entry_id"], muse_brief["entry_id"],
    }
    # Both copies came from one snapshot, so what was written against either is current.
    assert all(entry["genome_snapshot"]["is_current"] for entry in entries.values())
    assert entries[on_muse["entry_id"]]["content"] == "Reported on Muse: ferritin 640 ug/L."
    # Both devices revised the first brief. The incoming journal's choice stands and the other revision is kept.
    assert entries[brief["entry_id"]]["superseded_by"] == desktop_brief["entry_id"]
    current = call_operation("journal.summarize", {"scope": "genome"})["summary"]["summaries"]
    assert {entry["entry_id"] for entry in current} == {desktop_brief["entry_id"], muse_brief["entry_id"]}
    # Both revisions are listed for review as made in parallel. Neither gains a citation it never had.
    lost = entries[muse_brief["entry_id"]]
    assert "cited_entries" not in lost
    assert lost["review_reasons"] == ["revised_in_parallel"]
    assert entries[desktop_brief["entry_id"]]["review_reasons"] == ["revised_in_parallel"]
    to_review = call_operation("journal.summarize", {"scope": "genome"})["summary"]["entries_to_review"]
    assert {entry["entry_id"] for entry in to_review} == {muse_brief["entry_id"], desktop_brief["entry_id"]}
    # A later revision of the one that lost is still a parallel revision, here and on the device it returns to.
    later = _write("summary", "Brief revised again on Muse.", supersedes_entry_id=muse_brief["entry_id"])
    assert later["review_reasons"] == ["revised_in_parallel"]
    back = Path("three.agi.age")
    returned = _export(context.active_accessible_agi_record(), desktop, back)
    device("desktop", "receive")
    _restore_with_journal(back, returned, "Desktop owner")
    home = {entry["entry_id"]: entry for entry in _genome_entries()}
    assert home[brief["entry_id"]]["superseded_by"] == desktop_brief["entry_id"]
    for revision in (desktop_brief, later):
        assert home[revision["entry_id"]]["review_reasons"] == ["revised_in_parallel"]
    assert "cited_entries" not in home[later["entry_id"]]


def test_a_journal_that_cannot_be_written_leaves_the_restored_index_and_says_so(device, monkeypatch):
    original = _parse()
    device("muse")
    muse = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    _investigation()
    sent = _export(original, muse, Path("outbound.agi.age"))

    device("muse", "receive")
    from genomi.capabilities.journal.journal import _transfer

    def storage_full(records, **_):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patched:
        patched.setattr(_transfer, "_merge", storage_full)
        restored = _restore_with_journal(Path("outbound.agi.age"), sent, "Muse owner")
    assert restored["agi_id"] == context.active_accessible_agi_record()["agi_id"]
    assert restored["warnings"] == ["transfer_journal_not_restored:repeat_restore_with_the_same_files"]
    assert _genome_entries() == []

    repeated = _restore_with_journal(Path("outbound.agi.age"), sent, "Muse owner")
    assert repeated["journal_entries_added"] == 3
    assert len(_genome_entries()) == 3


def test_transfer_without_journal_entries_writes_no_journal_file(device):
    original = _parse()
    recipient = _invoke("prepare_transfer")["recipient"]
    package = Path("plain.agi.age")
    sent = _export(original, recipient, package)
    assert sent["journal_entry_count"] == 0
    assert "journal_file_name" not in sent
    assert not Path("plain.journal.age").exists()

    device("muse")
    muse = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    sent = _export(original, muse, Path("muse.agi.age"))
    device("muse")
    received = _restore(Path("muse.agi.age"), sent["sha256"], "Muse owner")
    assert received["journal_entry_count"] == 0
    assert received["journal_entries_added"] == 0


def test_an_existing_journal_file_is_replaced_only_with_the_file_overwrite_confirmation(device):
    original = _parse()
    recipient = _invoke("prepare_transfer")["recipient"]
    _investigation()
    package = Path("outbound.agi.age")
    first = _export(original, recipient, package)
    sealed = Path("outbound.journal.age")

    package.unlink()
    _export(original, recipient, package, rejected=True)
    assert not package.exists()
    assert hashlib.sha256(sealed.read_bytes()).hexdigest() == first["journal_sha256"]

    package.write_bytes(b"earlier export")
    _write("plan", "Check HFE next.")
    replaced = _export(original, recipient, package, overwrite_file_confirmed_by_user=True)
    assert replaced["journal_entry_count"] == 4
    assert replaced["journal_sha256"] == hashlib.sha256(sealed.read_bytes()).hexdigest()
    assert replaced["journal_sha256"] != first["journal_sha256"]


def test_restore_keeps_nothing_when_the_journal_is_not_the_one_sealed_with_the_index(device):
    device("muse")
    public = _invoke("prepare_transfer")["recipient"]

    device("desktop")
    original = _parse()
    _investigation()
    package = Path("first.agi.age")
    sent = _export(original, public, package)

    other = call_operation("genomi.parse_source", {
        "source": vcf("other.vcf", "1 77 rs77 C T . PASS . GT:DP:GQ 0/1:30:60")["path"],
        "user_nickname": "Desktop owner",
        "storage_mode": "compact",
    })
    assert other["status"] == "completed"
    _write("observation", "A different genome.", decision_status="supported", evidence_links=[ran("variant.resolve", "resolved-variant")])
    other_sent = _export(context.active_accessible_agi_record(), public, Path("second.agi.age"))

    malformed = pyrage.encrypt(json.dumps({"entries": "not records"}).encode(), [pyrage.x25519.Recipient.from_str(public)])
    Path("malformed.journal.age").write_bytes(malformed)

    device("muse", "receive")
    attempts = {
        "transfer_journal_mismatch": {"journal": "second.journal.age", "journal_sha256": other_sent["journal_sha256"]},
        "transfer_sha256_mismatch": {"journal": "first.journal.age", "journal_sha256": "0" * 64},
        "invalid_transfer_journal": {
            "journal": "malformed.journal.age", "journal_sha256": hashlib.sha256(malformed).hexdigest(),
        },
    }
    for reason, journal in attempts.items():
        rejected = _restore(package, sent["sha256"], "Muse owner", **journal, rejected=True)
        assert rejected["reason"] == reason
        assert context.load_registry()["agis"] == {}
    _restore(package, sent["sha256"], "Muse owner", journal="first.journal.age", rejected=True)
    assert context.load_registry()["agis"] == {}

    received = _restore_with_journal(package, sent, "Muse owner")
    assert received["journal_entries_added"] == 3


@pytest.mark.parametrize("corrected", [False, True])
def test_transfer_preserves_a_migrations_effect_on_the_journal(device, tmp_path, corrected):
    from tests.support.active_genome_index.migration_fixtures import registered_snapshot

    def prepare_previous(db):
        if corrected:
            db.execute("update records set genotype_quality=99 where pos=20")

    run = registered_snapshot(tmp_path, version=12, edit=prepare_previous)
    report = _write("patient_report", "I received the kit on Tuesday.")
    observation = _write("observation", "Heterozygous at rs20.", evidence_links=[ran("variant.resolve", rsid="rs20")])
    linked_plan = _write("plan", "Check this record again.", evidence_links=[ran("variant.resolve", rsid="rs20")])
    decision = _write("summary", "An earlier observation.", cited_entry_ids=[observation["entry_id"]])
    result = call_operation("active_genome_index.migrate", {"agi_snapshot_id": run["agi_snapshot_id"]})
    assert result["migration"] == "migrated"
    device("remote")
    recipient = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    package = Path("migrated.agi.age")
    sent = _export(context.active_agi_record(), recipient, package)
    device("remote", "receive")
    _restore_with_journal(package, sent, "Recipient")
    records = {x["entry_id"]: x for x in _genome_entries()}
    assert records[report["entry_id"]]["genome_snapshot"]["is_current"] is True
    for item in (observation, linked_plan, decision):
        restored = records[item["entry_id"]]
        assert restored["genome_snapshot"] == {"agi_snapshot_id": run["agi_snapshot_id"], "is_current": not corrected}
    if corrected:
        assert "cited_entry_recorded_against_earlier_genome_snapshot" in records[decision["entry_id"]]["review_reasons"]


def test_imported_source_for_wording_remains_a_pointer_after_a_second_transfer(device):
    original = _parse()
    device("review")
    recipient = _invoke("prepare_transfer")["recipient"]
    device("other")
    next_recipient = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    params = {"rsid": "rs42"}
    call_operation("variant.resolve", params)
    observation = _write(
        "observation", "This variant is pathogenic.",
        evidence_links=[{"operation": "variant.resolve", "params": params}],
    )
    summary = _write("summary", "Check the reported classification.",
                     decision_status="supported", cited_entry_ids=[observation["entry_id"]])
    file = Path("first.agi.age")
    sent = _export(original, recipient, file)
    device("review", "receive")
    _restore_with_journal(file, sent, "Review")
    plan = _write("plan", "Look up the source record.")
    forward = Path("forward.agi.age")
    onward = _export(context.active_accessible_agi_record(), next_recipient, forward)
    device("other", "receive")
    _restore_with_journal(forward, onward, "Other")
    entries = {entry["entry_id"]: entry for entry in _genome_entries()}
    assert entries[plan["entry_id"]]["content"] == plan["content"]
    prior, = entries[observation["entry_id"]]["evidence_links"]
    assert prior["host_supplied"] is True
    assert prior["linked_payload"]["recorded_on_another_computer"]["output_digest"] == (
        observation["evidence_links"][0]["output_digest"]
    )
    assert "supported_on_evidence_not_recorded_on_this_computer" in entries[summary["entry_id"]]["review_reasons"]
    with pytest.raises(OperationError) as error:
        _write("decision", "Proceed with interpretation.", decision_status="supported",
               cited_entry_ids=[observation["entry_id"]])
    assert error.value.code == "supported_claim_without_genomi_evidence_or_citation"


def test_a_nested_pointer_alone_cannot_authorize_carried_wording(device):
    from genomi.capabilities.journal.journal import _transfer

    snapshot = _parse()["agi_snapshot_id"]
    params = {"rsid": "rs42"}
    call_operation("variant.resolve", params)
    _write(
        "observation", "This variant is pathogenic.",
        evidence_links=[{"operation": "variant.resolve", "params": params}],
    )
    plain = Path("outgoing.json")
    _transfer.write_genome_records(plain, agi_snapshot_id=snapshot)
    records = json.loads(plain.read_bytes())
    link = records["entries"][0]["evidence_links"][0]
    pointer = {field: link[field] for field in ("input_digest", "output_digest")}
    link.update(input_digest=None, output_digest=None, linked_payload={"recorded_on_another_computer": pointer})
    plain.write_text(json.dumps(records))
    with pytest.raises(_transfer.JournalError) as refused:
        _transfer.read_genome_records(plain, copied_from_agi_snapshot_id=snapshot)
    assert refused.value.code == "transfer_journal_entry_refused"

    link["transferred_call"] = True
    pointer.pop("output_digest")
    plain.write_text(json.dumps(records))
    with pytest.raises(_transfer.JournalError) as malformed:
        _transfer.read_genome_records(plain, copied_from_agi_snapshot_id=snapshot)
    assert malformed.value.code == "invalid_transfer_journal"


@pytest.mark.parametrize("baseline", ["sample_only", "matched", "empty"])
def test_returning_a_journal_distinguishes_local_calls_from_calls_on_the_other_computer(device, baseline):
    import gzip

    from genomi.runtime.libraries import manager

    def install(rsid, significance):
        source = Path(manager.status("clinvar-grch38")["required_paths"][0])
        source.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(source, "wt") as out:
            out.write(
                "##fileformat=VCFv4.2\n##reference=GRCh38\n##fileDate=20260201\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
                f"1\t23\t9001\tA\tG\t.\t.\tRS={rsid};CLNSIG={significance}\n"
            )
        manager.materialize_clinvar_index("GRCh38")

    original = _parse()
    desktop = _invoke("prepare_transfer")["recipient"]
    device("laptop")
    laptop = _invoke("prepare_transfer")["recipient"]
    device("desktop")

    def record(content):
        params = {"rsid": "rs42"}
        call_operation("variant.resolve", params)
        return _write("observation", content, decision_status="supported",
                      evidence_links=[{"operation": "variant.resolve", "params": params}])

    if baseline != "sample_only":
        install(42 if baseline == "matched" else 43, "Uncertain_significance")
        reading = call_operation("variant.resolve", {"rsid": "rs42"})["public_context"]
        assert reading.get("clinvar_verified_release")
        assert bool(reading["clinvar_by_rsid"]) == (baseline == "matched")
    local = record("First review.")
    first = Path("first.agi.age")
    sent = _export(original, laptop, first)
    device("laptop")
    _restore_with_journal(first, sent, "Laptop")
    remote = record("Second review.")
    back = Path("returned.agi.age")
    returned = _export(context.active_accessible_agi_record(), desktop, back)
    device("desktop")
    _restore_with_journal(back, returned, "Desktop owner", replace_agi_snapshot_id=original["agi_snapshot_id"],
                          overwrite_index_confirmed_by_user=True)
    entries = {entry["entry_id"]: entry for entry in _genome_entries()}
    home = entries[local["entry_id"]]
    assert home["evidence_links"] == local["evidence_links"]
    assert "review_reasons" not in home
    other = entries[remote["entry_id"]]
    assert other["evidence_links"][0]["host_supplied"]
    assert other["review_reasons"] == ["supported_on_evidence_not_recorded_on_this_computer"]
    assert _write("decision", "Use the original record.", decision_status="supported",
                  cited_entry_ids=[home["entry_id"]])["decision_status"] == "supported"
    with pytest.raises(OperationError) as refused:
        _write("decision", "Use the later record.", decision_status="supported", cited_entry_ids=[other["entry_id"]])
    assert refused.value.code == "supported_claim_without_genomi_evidence_or_citation"
    if baseline != "sample_only":
        install(42, "Benign")
        reviewed = {entry["entry_id"]: entry for entry in _genome_entries()}
        assert reviewed[home["entry_id"]]["review_reasons"] == ["clinvar_evidence_changed"]
        assert reviewed[other["entry_id"]]["review_reasons"] == ["supported_on_evidence_not_recorded_on_this_computer"]
        with pytest.raises(OperationError) as refused:
            _write("decision", "Use the old reading.", decision_status="supported", cited_entry_ids=[home["entry_id"]])
        assert refused.value.code == "supported_claim_without_genomi_evidence_or_citation"


@pytest.mark.parametrize("corrected", [True, False])
def test_imported_history_reflects_the_verified_transfer_measurements(device, monkeypatch, corrected):
    from tests.support.active_genome_index.migration_fixtures import stage_portable_version

    original = _parse()
    note = _write("patient_report", "Patient described a long walk.")
    finding = _write("observation", "The original analysis reported a genotype.")
    device("receiver")
    recipient = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    package = Path("delivery.agi.age")
    with monkeypatch.context() as writer:
        stage_portable_version(writer, edit="update records set depth=75" if corrected else None)
        sent = _export(original, recipient, package)
    device("receiver", "receive")
    for _ in range(2):
        _restore_with_journal(package, sent, "Owner")
        entries = {entry["entry_id"]: entry for entry in _genome_entries()}
        assert entries[note["entry_id"]]["genome_snapshot"]["is_current"]
        assert entries[finding["entry_id"]]["genome_snapshot"]["is_current"] is not corrected

    # Send on from the current writer. A second hop must retain the first
    # correction without changing ordinary, independent notes.
    current = context.active_accessible_agi_record()
    device("next")
    next_recipient = _invoke("prepare_transfer")["recipient"]
    device("receiver", "receive")
    forwarded = Path("next.agi.age")
    sent = _export(current, next_recipient, forwarded)
    device("next")
    _restore_with_journal(forwarded, sent, "Owner")
    entries = {entry["entry_id"]: entry for entry in _genome_entries()}
    assert entries[note["entry_id"]]["genome_snapshot"]["is_current"]
    assert entries[finding["entry_id"]]["genome_snapshot"]["is_current"] is not corrected
