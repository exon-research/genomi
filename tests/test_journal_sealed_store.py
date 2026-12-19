"""A journal is only ever encrypted on disk, and its key is kept apart from it."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import textwrap

import pytest

from genomi.capabilities.journal import journal
from genomi.capabilities.journal.journal import _sealing, _store
from genomi.operations import OperationError, call_operation
from genomi.runtime import store_keys
from tests.test_multi_intake import vcf

NOTE = "rs42 is heterozygous at depth 30 in the zebrafinch run."


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.setenv("GENOMI_SESSION_ID", "first-chat")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    monkeypatch.setattr(store_keys, "_KNOWN", {})
    return monkeypatch


def genome() -> str:
    source = vcf("alice.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60")["path"]
    return call_operation("genomi.parse_source", {"source": source, "user_nickname": "Alice"})["active_genome_index"]["agi_id"]


def write(content: str = NOTE, scope: str = "genome") -> dict:
    return call_operation("journal.append_entry", {"scope": scope, "entry_type": "observation", "content": content})


def notes(scope: str = "genome") -> list[str]:
    return [entry["content"] for entry in call_operation("journal.search_entries", {"scope": scope})["entries"]]


def refusal(operation: str = "journal.search_entries") -> str:
    with pytest.raises(OperationError) as raised:
        call_operation(operation, {"scope": "genome"} if operation == "journal.search_entries" else {
            "scope": "genome", "entry_type": "observation", "content": "A later note."})
    return raised.value.code


class Keyring:
    """An operating system keyring, as Genomi uses one."""

    def __init__(self):
        self.held: dict[tuple[str, str], str] = {}

    def get_password(self, service, name):
        return self.held.get((service, name))

    def set_password(self, service, name, value):
        self.held[(service, name)] = value

    def delete_password(self, service, name):
        del self.held[(service, name)]


def test_nothing_of_a_journal_can_be_read_from_its_file(chat):
    genome()
    write()
    path = journal.journal_db_path("genome")
    sealed = path.read_bytes()
    assert sealed.startswith(b"GENOMI-SEALED-SQLITE")
    for readable in (b"zebrafinch", b"rs42", b"journal_entries", b"observation", b"SQLite format 3"):
        assert readable not in sealed
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert notes() == [NOTE]
    # Reading changes nothing on disk, and each change is sealed afresh.
    assert path.read_bytes() == sealed
    write("A second note about rs42.")
    resealed = path.read_bytes()
    assert resealed[:64] != sealed[:64] and len(resealed) >= len(sealed)
    assert sorted(notes()) == sorted([NOTE, "A second note about rs42."])
    assert sorted(entry.name for entry in path.parent.iterdir() if "journal" in entry.name) == [".journal.sqlite.lock", "journal.sqlite"]


def test_the_key_is_kept_under_the_data_root_and_a_copied_journal_does_not_open_without_it(chat, tmp_path):
    genome()
    write()
    path = journal.journal_db_path("genome")
    # One key for the journal and one for the list of earlier journals.
    keys = sorted((tmp_path / "home" / "store-keys").iterdir(), key=lambda key: key.name.startswith("earlier-journals-list-"))
    assert len(keys) == 2 and stat.S_IMODE(keys[1].stat().st_mode) == 0o600 and stat.S_IMODE(keys[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(keys[0].parent.stat().st_mode) == 0o700
    assert keys[0].parent not in path.parents
    assert call_operation("genomi.list_resources", {})["resource_groups"]["journal"][2]["type"] == "sealed_sqlite"

    sealed = path.read_bytes()
    held = keys[0].read_bytes()
    keys[0].unlink()
    chat.setattr(store_keys, "_KNOWN", {})
    assert refusal() == "sealed_store_key_unavailable"
    assert refusal("journal.append_entry") == "sealed_store_key_unavailable"
    assert path.read_bytes() == sealed and list(keys[0].parent.iterdir()) == [keys[1]]
    keys[0].write_bytes(held)
    os.chmod(keys[0], 0o600)
    assert notes() == [NOTE]


def test_an_altered_journal_is_refused_and_left_as_it_is(chat):
    genome()
    write()
    path = journal.journal_db_path("genome")
    sealed = bytearray(path.read_bytes())
    for position in (30, 60, len(sealed) - 1):
        altered = bytearray(sealed)
        altered[position] ^= 1
        path.write_bytes(altered)
        assert refusal() in {"sealed_store_unreadable", "sealed_store_key_unavailable"}, position
        assert refusal("journal.append_entry") in {"sealed_store_unreadable", "sealed_store_key_unavailable"}
        assert path.read_bytes() == bytes(altered)
    path.write_bytes(sealed)
    assert notes() == [NOTE]


def test_on_a_machine_with_a_keyring_the_key_lives_there(chat, tmp_path):
    keyring = Keyring()
    chat.setattr(store_keys, "_native_keyring", lambda: keyring)
    genome()
    write()
    write("A session note.", scope="session")
    assert len(keyring.held) == 3  # Two journals and the list of earlier journals.
    assert not (tmp_path / "home" / "store-keys").exists()
    resources = call_operation("genomi.list_resources", {})["resource_groups"]["journal"]
    assert resources[0]["key_storage"] == "os_keyring"
    chat.setattr(store_keys, "_KNOWN", {})
    assert notes() == [NOTE]
    # Without that keyring the journal stays closed.
    chat.setattr(store_keys, "_native_keyring", lambda: None)
    chat.setattr(store_keys, "_KNOWN", {})
    assert refusal() == "sealed_store_key_unavailable"


def test_a_keyring_that_does_not_keep_the_key_is_not_trusted_with_it(chat, tmp_path):
    class Forgetful(Keyring):
        def set_password(self, service, name, value):
            pass

    chat.setattr(store_keys, "_native_keyring", lambda: Forgetful())
    write("A session note.", scope="session")
    assert len(list((tmp_path / "home" / "store-keys").iterdir())) == 2
    chat.setattr(store_keys, "_KNOWN", {})
    assert notes("session") == ["A session note."]
    assert call_operation("genomi.list_resources", {})["resource_groups"]["journal"][0]["key_storage"] == "key_file"


def earlier(tmp_path):
    """Put this computer back to how an earlier Genomi left it: every journal a plain database, none listed."""
    for sealed in list(tmp_path.rglob("journal.sqlite")):
        with _store._connect(sealed) as connection:
            plain = connection.serialize()
        sealed.write_bytes(plain)
    forget_the_listing(tmp_path)
    path = journal.journal_db_path("genome")
    return path, path.read_bytes()


def forget_the_listing(tmp_path):
    store_keys.forget_key(_sealing.list_key_id())
    (tmp_path / "home" / "journals" / "earlier-journals.sealed").unlink(missing_ok=True)


def test_a_journal_an_earlier_genomi_wrote_is_sealed_when_journals_are_first_used(chat, tmp_path):
    genome()
    write()
    path, _ = earlier(tmp_path)
    assert notes() == [NOTE]
    assert path.read_bytes().startswith(b"GENOMI-SEALED-SQLITE") and b"zebrafinch" not in path.read_bytes()
    write("A note after sealing.")
    assert sorted(notes()) == sorted([NOTE, "A note after sealing."])


def test_a_plain_database_that_appears_later_is_never_taken_for_a_journal(chat, tmp_path):
    genome()
    write()
    path = journal.journal_db_path("genome")
    with _store._connect(path) as connection:
        plain = connection.serialize()
    sealed = path.read_bytes()
    path.write_bytes(plain)
    assert refusal() == "sealed_store_unreadable"
    assert refusal("journal.append_entry") == "sealed_store_unreadable"
    # Updating this computer does not seal it either: it was not here when the earlier journals were listed.
    assert journal.seal_earlier_journals()["sealed_journal_count"] == 0
    assert refusal() == "sealed_store_unreadable" and path.read_bytes() == plain
    path.write_bytes(sealed)
    assert notes() == [NOTE]


def test_an_earlier_journal_whose_folder_is_away_is_sealed_by_the_update_that_finds_it(chat, tmp_path):
    genome()
    write()
    path, _ = earlier(tmp_path)
    away = tmp_path / "drive-not-attached"
    path.parent.rename(away)
    assert journal.seal_earlier_journals() == {
        "status": "completed", "sealed_journal_count": 0, "not_sealed_journal_count": 0, "waiting_for_folder_count": 1,
    }
    away.rename(path.parent)
    assert journal.seal_earlier_journals() == {
        "status": "completed", "sealed_journal_count": 1, "not_sealed_journal_count": 0, "waiting_for_folder_count": 0,
    }
    assert notes() == [NOTE]


def test_an_earlier_journal_that_could_not_be_sealed_when_listed_is_sealed_when_next_used(chat, tmp_path):
    genome()
    write()
    path, _ = earlier(tmp_path)
    away = tmp_path / "drive-not-attached"
    path.parent.rename(away)
    assert journal.seal_earlier_journals()["waiting_for_folder_count"] == 1
    away.rename(path.parent)
    assert notes() == [NOTE]
    assert path.read_bytes().startswith(b"GENOMI-SEALED-SQLITE")
    assert journal.seal_earlier_journals()["sealed_journal_count"] == 0


def test_losing_the_record_of_the_listing_does_not_get_a_planted_file_sealed(chat, tmp_path):
    genome()
    write()
    write("A session note.", scope="session")
    path = journal.journal_db_path("genome")
    with _store._connect(path) as connection:
        planted = connection.serialize()
    path.write_bytes(planted)
    # The list and its key are removed, as by someone who can write to Genomi's folder.
    forget_the_listing(tmp_path)
    assert refusal() == "sealed_store_unreadable"
    assert journal.seal_earlier_journals()["sealed_journal_count"] == 0
    assert path.read_bytes() == planted


def test_a_list_someone_altered_names_no_journal(chat, tmp_path):
    import base64
    import json

    genome()
    write()
    path = journal.journal_db_path("genome")
    with _store._connect(path) as connection:
        planted = connection.serialize()
    path.write_bytes(planted)
    listed = tmp_path / "home" / "journals" / "earlier-journals.sealed"
    for altered in (json.dumps({"waiting": [str(path)]}).encode(), base64.b64encode(b"x" * 64), listed.read_bytes()[:-8] + b"AAAAAA=="):
        listed.write_bytes(altered)
        assert journal.seal_earlier_journals()["sealed_journal_count"] == 0
        assert refusal() == "sealed_store_unreadable" and path.read_bytes() == planted


def test_work_that_fails_inside_an_opening_is_not_kept(chat):
    write("The first note.", scope="project")
    path = journal.journal_db_path("project")
    with _store._connect(path) as outer:
        with pytest.raises(RuntimeError):
            with _store._connect(path) as inner:
                assert inner is outer
                inner.execute("create table half_done (n)")
                raise RuntimeError("stopped")
        outer.execute("create table kept_by_the_outer_work (n)")
    with _store._connect(path) as connection:
        assert [row[0] for row in connection.execute("select name from sqlite_master where name in ('half_done', 'kept_by_the_outer_work')")] == ["kept_by_the_outer_work"]


def test_a_failure_inside_an_opening_that_set_up_the_journal_keeps_the_work_around_it(chat):
    write("The first note.", scope="project")
    path = journal.journal_db_path("project")
    with _store._connect(path) as outer:
        outer.execute("create table before_the_failure (n)")
        with pytest.raises(RuntimeError):
            with _store._connect(path) as inner:
                _store._init_schema(inner)
                inner.execute("create table half_done (n)")
                raise RuntimeError("stopped")
        outer.execute("create table after_the_failure (n)")
    with _store._connect(path) as connection:
        kept = {row[0] for row in connection.execute("select name from sqlite_master where type = 'table'")}
    assert {"before_the_failure", "after_the_failure"} <= kept and "half_done" not in kept
    assert notes("project") == ["The first note."]


def test_a_removal_that_fails_leaves_the_journal_readable(chat, tmp_path):
    agi_id = genome()
    write()
    import shutil

    def fail(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(path))

    with chat.context() as patch:
        patch.setattr(shutil, "rmtree", fail)
        try:
            call_operation("active_genome_index.remove", {"agi_id": agi_id, "confirmed_by_user": True})
        except (OperationError, OSError):
            pass
    with _store._connect(next((tmp_path / "home").rglob("vcf-*/journal.sqlite"))) as connection:
        assert connection.execute("select content from journal_entries").fetchone()[0] == NOTE


def test_a_removal_that_takes_only_a_copy_of_the_journal_keeps_the_key_they_share(chat, tmp_path):
    agi_id = genome()
    write()
    import shutil

    stored = next((tmp_path / "home").rglob("vcf-*/journal.sqlite"))
    copy = stored.with_name("journal.sqlite.interrupted")
    copy.write_bytes(stored.read_bytes())

    def take_only_the_copy(path, *args, **kwargs):
        copy.unlink()
        raise PermissionError(13, "Permission denied", str(path))

    with chat.context() as patch:
        patch.setattr(shutil, "rmtree", take_only_the_copy)
        try:
            call_operation("active_genome_index.remove", {"agi_id": agi_id, "confirmed_by_user": True})
        except (OperationError, OSError):
            pass
    chat.setattr(store_keys, "_KNOWN", {})
    with _store._connect(stored) as connection:
        assert connection.execute("select content from journal_entries").fetchone()[0] == NOTE


def test_one_journal_reached_through_a_linked_folder_is_one_journal(chat, tmp_path):
    write("The first note.", scope="project")
    path = journal.journal_db_path("project")
    (tmp_path / "linked").symlink_to(path.parent, target_is_directory=True)
    with _store._connect(path) as direct:
        with _store._connect(tmp_path / "linked" / path.name) as linked:
            assert linked is direct


def test_removing_a_genome_removes_the_key_of_its_journal(chat, tmp_path):
    agi_id = genome()
    write()
    write("A session note.", scope="session")
    keys = tmp_path / "home" / "store-keys"
    journal_keys = lambda: [key for key in keys.iterdir() if not key.name.startswith("earlier-journals-list-")]  # noqa: E731
    assert len(journal_keys()) == 2
    call_operation("active_genome_index.remove", {"agi_id": agi_id, "confirmed_by_user": True})
    assert len(journal_keys()) == 1
    assert notes("session") == ["A session note."]


def test_processes_writing_one_journal_at_once_each_keep_their_note(chat, tmp_path):
    writer = textwrap.dedent(
        """
        import sys
        from genomi.operations import call_operation
        for index in range(5):
            call_operation("journal.append_entry", {"scope": "project", "entry_type": "observation",
                                                    "content": f"writer {sys.argv[1]} note {index}"})
        """
    )
    write("The first note.", scope="project")
    running = [subprocess.Popen([sys.executable, "-c", writer, str(number)], cwd=tmp_path) for number in range(4)]
    assert [process.wait(timeout=120) for process in running] == [0, 0, 0, 0]
    assert sorted(notes("project")) == sorted(
        ["The first note.", *(f"writer {number} note {index}" for number in range(4) for index in range(5))]
    )


def test_an_earlier_journal_that_does_not_open_here_does_not_stop_a_new_parse(chat, tmp_path):
    genome()
    write()
    for key in (tmp_path / "home" / "store-keys").iterdir():
        key.unlink()
    chat.setattr(store_keys, "_KNOWN", {})
    # Another chat is given the same file with new content: the earlier index's journal cannot be read here.
    chat.setenv("GENOMI_SESSION_ID", "second-chat")
    source = vcf("alice.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 1/1:30:60")["path"]
    parsed = call_operation("genomi.parse_source", {"source": source, "user_nickname": "Alice"})
    assert parsed["status"] == "completed"
    assert [warning["code"] for warning in parsed["warnings"]] == [
        "earlier_index_journal_not_kept:ask_user_to_approve_earlier_index_then_parse_again"
    ]
