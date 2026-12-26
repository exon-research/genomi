"""Continuity of journals during publication, profile changes and offline transfers."""

import hashlib
from pathlib import Path

import pytest

from genomi.operations import call_operation
from genomi.runtime import context
from tests.support.journal_links import ran
from tests.test_agi_transfer import device as device, _export, _invoke, _parse, _restore
from tests.test_agi_transfer_journal import _genome_entries, _restore_with_journal, _write
from tests.test_multi_intake import vcf


@pytest.mark.parametrize("overwrite", [False, True])
def test_journal_and_index_are_preserved_together_if_either_publication_fails(device, monkeypatch, overwrite):
    from genomi.active_genome_index.portable import transfer

    run = _parse()
    recipient = _invoke("prepare_transfer")["recipient"]
    _write("plan", "Review the delivery.")
    directory = Path("transfers")
    directory.mkdir()
    path = directory / "delivery.agi.age"
    if overwrite:
        _export(run, recipient, path)
    expected = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in directory.iterdir()}
    _write("plan", "Review another observation.")
    publish = transfer._publish
    for step in (1, 2):
        attempts = []

        def interrupted(pending, destination, target):
            attempts.append(destination)
            if len(attempts) == step:
                raise OSError("Unavailable storage")
            publish(pending, destination, target)

        with monkeypatch.context() as broken:
            broken.setattr(transfer, "_publish", interrupted)
            _export(run, recipient, path, overwrite_file_confirmed_by_user=overwrite, rejected=True)
        assert len(attempts) == step
        assert {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in directory.iterdir()} == expected


@pytest.mark.parametrize("corrected", [True, False])
def test_copy_provenance_survives_an_index_only_hop_before_notes_are_added(device, monkeypatch, corrected):
    from tests.support.active_genome_index.migration_fixtures import stage_portable_version

    original = _parse()
    desktop = _invoke("prepare_transfer")["recipient"]
    device("receiver")
    recipient = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    path = Path("index.agi.age")
    with monkeypatch.context() as writer:
        stage_portable_version(writer, edit="update records set depth=71" if corrected else None)
        sent = _export(original, recipient, path)
    assert not sent.get("journal_file_name")
    plan = _write("plan", "Review the delivery.")
    observation = _write("observation", "The call was examined.",
                         evidence_links=[ran("active_genome_index.classify_genotype_support", rsid="rs42")])
    device("receiver")
    _restore(path, sent["sha256"], "Owner")
    later = _write("plan", "Review the annotation.")
    incoming = Path("incoming.agi.age")
    back = _export(context.active_accessible_agi_record(), desktop, incoming)
    device("desktop")
    _restore_with_journal(incoming, back, "Desktop owner",
                          replace_agi_snapshot_id=original["agi_snapshot_id"], overwrite_index_confirmed_by_user=True)
    entries = {e["entry_id"]: e for e in _genome_entries()}
    assert all(entries[e["entry_id"]]["genome_snapshot"]["is_current"] for e in (plan, later))
    finding = entries[observation["entry_id"]]
    assert finding["genome_snapshot"]["is_current"] is not corrected
    assert finding["evidence_links"] == observation["evidence_links"]


@pytest.mark.parametrize("replace", [False, True])
def test_restore_keeps_both_journals_with_the_published_index_when_selection_changes(device, monkeypatch, replace):
    from genomi.runtime.context import agi_portable

    device("receiver")
    other = vcf("other.vcf", "1 27 rs27 A G . PASS . GT:DP:GQ 0/1:29:65")
    call_operation("genomi.parse_source", {"user_nickname": "Other", "source": other["path"]})
    unrelated = _write("plan", "Review this separate profile.")
    options = {}
    retained = set()
    if replace:
        prior = vcf("prior.vcf", "1 28 rs28 C T . PASS . GT:DP:GQ 0/1:27:65")
        call_operation("genomi.parse_source", {"user_nickname": "Case", "source": prior["path"]})
        retained.add(_write("plan", "Review the earlier source.")["entry_id"])
        options = {"replace_agi_snapshot_id": context.active_accessible_agi_record()["agi_snapshot_id"],
                   "overwrite_index_confirmed_by_user": True}
    recipient = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    run = _parse()
    retained.add(_write("plan", "Review the incoming source.")["entry_id"])
    path = Path("incoming.agi.age")
    sent = _export(run, recipient, path)

    device("receiver")
    publish = agi_portable._publish

    def change_selection(*args, **kwargs):
        result = publish(*args, **kwargs)
        _invoke("select_user", nickname="Other")
        return result

    monkeypatch.setattr(agi_portable, "_publish", change_selection)
    restored = _restore_with_journal(path, sent, "Case", **options)
    assert {e["entry_id"] for e in _genome_entries()} == {unrelated["entry_id"]}
    assert restored["journal_entries_added"] == 1
    _invoke("select_user", nickname="Case")
    assert {e["entry_id"] for e in _genome_entries()} == retained


def test_restore_reports_unavailable_journal_when_publication_grant_is_revoked(device, monkeypatch):
    from genomi.runtime.context import agi_portable

    run = _parse()
    _write("plan", "Review the delivery.")
    device("receiver")
    recipient = _invoke("prepare_transfer")["recipient"]
    device("desktop")
    path = Path("incoming.agi.age")
    sent = _export(run, recipient, path)
    device("receiver")
    publish = agi_portable._publish

    def withdraw(*args, **kwargs):
        result = publish(*args, **kwargs)
        _invoke("revoke_access", agi_id=result["agi_id"])
        return result

    monkeypatch.setattr(agi_portable, "_publish", withdraw)
    restored = _restore_with_journal(path, sent, "Case")
    assert restored["warnings"] == ["transfer_journal_not_restored:repeat_restore_with_the_same_files"]
    assert context.active_accessible_agi_record() is None
    monkeypatch.setattr(agi_portable, "_publish", publish)
    assert _restore_with_journal(path, sent, "Case")["journal_entries_added"] == 1
