"""One-way upgrades of approved snapshots after every source and build is offline."""

import os
from pathlib import Path
import shutil

import pytest

from genomi.active_genome_index import migration
from genomi.active_genome_index._agi_schema import SCHEMA_VERSION, _upsert_metadata
from genomi.active_genome_index.multi_evidence import tracks
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.active_genome_index.revisions import compute_agi_artifact_sha256
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import background_jobs, context
from genomi.runtime.context import storage
from genomi.runtime.context.agi_migration import schedule_agi_migrations
from tests.support.active_genome_index.migration_fixtures import ANNOTATION, registered_group, registered_snapshot


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "offline-upgrade")
    monkeypatch.setenv("GENOMI_CONTEXT", "")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")


def migrate(run):
    return call_operation("active_genome_index.migrate", {"agi_snapshot_id": run["agi_snapshot_id"]})


def reader(run):
    return open_reader(run["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE,
                       expected_artifact_sha256=run["agi_artifact_sha256"], expected_snapshot_id=run["agi_snapshot_id"])


def test_journal_entries_stay_current_after_migration(tmp_path):
    old = registered_snapshot(tmp_path, version=11)
    written = call_operation(
        "journal.append_entry",
        {"scope": "genome", "entry_type": "patient_report", "content": "Ferritin 640 ug/L on two tests."},
    )["entry"]
    assert written["genome_snapshot"] == {"agi_snapshot_id": old["agi_snapshot_id"], "is_current": True}

    assert migrate(old)["migration"] == "migrated"

    kept, = call_operation("journal.search_entries", {"scope": "genome"})["entries"]
    assert kept["entry_id"] == written["entry_id"]
    assert kept["genome_snapshot"] == {"agi_snapshot_id": old["agi_snapshot_id"], "is_current": True}
    assert call_operation("journal.summarize", {"scope": "genome"})["summary"]["entries_to_review"] == []


@pytest.mark.parametrize("version", [9, 10, 11, 12])
def test_info_reference_no_calls_quality_and_history_survive_offline_migration(tmp_path, version):
    old = registered_snapshot(tmp_path, version=version)
    before = context.load_registry()
    result = migrate(old)
    assert result["migration"] == "migrated"
    assert result["verified"] == {"records": 3, "depth_runs": 0}
    assert result["previous_agi_snapshot_id"] == old["agi_snapshot_id"]
    current = context.active_agi_record()
    assert current["agi_id"] == old["agi_id"]
    assert current["agi_snapshot_id"] == result["agi_snapshot_id"] != old["agi_snapshot_id"]
    assert current["agi_schema_version"] == SCHEMA_VERSION
    assert current["source_content_sha256"] == old["source_content_sha256"]
    assert current["outputs"]["agi_path"] == current["agi_path"]
    assert Path(current["agi_path"]).stat().st_mode & 0o222 == 0
    registry = context.load_registry()
    assert registry["users"] == before["users"]
    assert registry["agi_revisions"][old["agi_snapshot_id"]] == before["agi_revisions"][old["agi_snapshot_id"]]
    assert compute_agi_artifact_sha256(old["agi_path"]) == old["agi_artifact_sha256"]
    agi = reader(current)
    assert agi.complete
    call = agi.query_rsid("rs20")[0]
    assert (call["info_raw"], call["genotype_quality"], call["sample"]["AD"]) == (ANNOTATION, 43, "14,18")
    assert agi.query_rsid("rs93")[0]["info_raw"] == "123"
    assert agi.query_rsid("rs93")[0]["record_kind"] == "no_call"
    assert agi.classify_site_calls([("1", 57)])[0] == {"state": "called", "record_kind": "reference_block"}
    assert migrate(current)["migration"] == "already_current"
    assert migrate(old)["reason"] == "agi_snapshot_superseded"
    assert len(context.load_registry()["agi_revisions"]) == 2


@pytest.mark.parametrize(("version", "edit", "reason"), [
    (8, None, "unverified_reference_confidence"),
    (SCHEMA_VERSION + 1, None, "active_genome_index_schema_too_new"),
    (9, lambda db: db.execute("update records set end=92 where pos=25"), "ambiguous_reference_run_annotations"),
    (11, lambda db: _upsert_metadata(db, "max_records", 3), "sampled_agi_build"),
    (11, lambda db: _upsert_metadata(db, "active_genome_index_complete", False), "incomplete_agi_build"),
    (11, lambda db: _upsert_metadata(db, "source_kind", "consumer_genotype_array"), "incomplete_array_no_call_evidence"),
    (11, lambda db: db.execute("update records set info=x'1234'"), "invalid_agi_annotation"),
    (11, lambda db: db.execute("delete from records where pos=20"), "agi_migration_verification_failed"),
    (12, lambda db: db.execute("drop table info_blocks"), "missing_agi_evidence_tables"),
    (12, lambda db: db.execute("create table unmatched(raw text)"), "unsupported_agi_tables"),
])
def test_unsupported_or_incomplete_snapshots_fail_without_minting_a_revision(tmp_path, version, edit, reason):
    old = registered_snapshot(tmp_path, version=version, edit=edit)
    before = context.load_registry()
    blocked = migrate(old)
    assert (blocked["status"], blocked["reason"]) == ("blocked", reason)
    assert context.load_registry() == before
    assert list(Path(old["agi_path"]).parent.glob("*.sqlite")) == [Path(old["agi_path"])]


def test_repair_missing_query_index_in_current_schema(tmp_path):
    old = registered_snapshot(tmp_path, version=SCHEMA_VERSION, edit=lambda db: db.execute("drop index records_multiple_ids_idx"))
    assert migrate(old)["migration"] == "migrated"
    updated = context.active_agi_record()
    assert reader(updated).query_rsid("rs20")[0]["genotype"] == "0/1"
    assert schedule_agi_migrations(SCHEMA_VERSION)["stale"] == 0


def test_registered_digest_rechecked_even_for_current_snapshot(tmp_path):
    old = registered_snapshot(tmp_path, version=SCHEMA_VERSION)
    path = Path(old["agi_path"])
    path.chmod(0o600)
    with path.open("ab") as file:
        file.write(b"changed")
    assert migrate(old)["reason"] == "agi_revision_integrity_failed"
    assert context.active_agi_record()["agi_snapshot_id"] == old["agi_snapshot_id"]


def test_revocation_before_publication_retains_the_prior_selection(tmp_path, monkeypatch):
    old = registered_snapshot(tmp_path)
    original = migration._write_revision

    def stage_then_revoke(*args):
        result = original(*args)
        context.revoke_agi_access()
        return result

    monkeypatch.setattr(migration, "_write_revision", stage_then_revoke)
    assert migrate(old)["reason"] == "agi_session_approval_required"
    assert context.active_agi_record()["agi_snapshot_id"] == old["agi_snapshot_id"]
    assert list(Path(old["agi_path"]).parent.glob("*.sqlite")) == [Path(old["agi_path"])]


def test_migration_checks_target_grant_and_preserves_a_different_active_user(tmp_path, monkeypatch):
    old = registered_snapshot(tmp_path, grant=False)
    assert migrate(old)["reason"] == "agi_session_approval_required"
    context.approve_agi_access(agi_id=old["agi_id"])
    other = registered_group(tmp_path, owner="Other")
    assert migrate(old)["migration"] == "migrated"
    assert context.active_agi_record()["agi_snapshot_id"] == other["agi_snapshot_id"]
    with monkeypatch.context() as changed:
        changed.setenv("GENOMI_SESSION_ID", "unrelated")
        assert migrate(other)["reason"] == "agi_session_approval_required"


def test_background_upgrade_can_be_collected_after_snapshot_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join((str(Path(__file__).resolve().parents[1] / "src"),
                                                      os.getenv("PYTHONPATH", ""))))
    old = registered_snapshot(tmp_path)
    plan = schedule_agi_migrations(SCHEMA_VERSION)
    job_id = plan["launched"][0]["job_id"]
    job = background_jobs.wait_for_job(job_id, timeout_seconds=60)
    assert job["status"] == "completed", job.get("error")
    result = call_operation("genomi.check_background_job", {"job_id": job_id})["operation_result"]
    assert result["previous_agi_snapshot_id"] == old["agi_snapshot_id"]
    assert result["agi_snapshot_id"] == context.active_agi_record()["agi_snapshot_id"]
    context.revoke_agi_access()
    with pytest.raises(OperationError) as revoked:
        call_operation("genomi.check_background_job", {"job_id": job_id})
    assert revoked.value.code == "background_job_context_changed"


def test_group_preserves_sparse_record_ids_and_event_masks(tmp_path):
    def edit(db):
        db.execute("update records set rowid=42")
        db.execute("insert into agi_original_filters values (42,'PASS')")

    old = registered_group(tmp_path, edit=edit)
    assert migrate(old)["migration"] == "migrated"
    agi = reader(context.active_agi_record())
    assert agi.multi_evidence("1", 74, 84)["structural_observations"][0]["event_type"] == "DEL"
    with agi.connect() as db:
        assert tuple(db.execute("""select r.rsid,f.filter from records r
            join agi_original_filters f on r.rowid=f.record_id""").fetchone()) == ("rs201", "PASS")


@pytest.mark.skipif(not shutil.which("bcftools") or not shutil.which("samtools"), reason="native alignment tools")
def test_legacy_bam_and_cram_tracks_are_reencoded_independently(tmp_path):
    expected = []

    def old_layout(db):
        observed = tracks(db, "1", 1, 300)
        expected.extend(sorted(tuple(row[key] for key in ("member", "chrom", "pos", "end", "depth"))
                               for row in observed["alignment_depth"]))
        for member in observed["members"]:
            member.pop("shared_depth_member", None)
            member.pop("read_comparison", None)
        _upsert_metadata(db, "members", observed["members"])
        db.execute("delete from metadata where key='agi_read_signatures'")
        db.executescript("""
            drop table agi_depth_blocks;
            drop table agi_member_identity;
            drop table agi_original_filters;
            create table agi_depth(member integer, chrom text, pos integer, end integer, depth integer);
            create index agi_depth_region on agi_depth(chrom,pos,end);
        """)
        db.executemany("insert into agi_depth values (?,?,?,?,?)", expected)

    old = registered_group(tmp_path, alignment=True, edit=old_layout)
    result = migrate(old)
    assert result["verified"]["depth_runs"] == len(expected) > 0
    agi = reader(context.active_agi_record())
    observed = agi.multi_evidence("1", 1, 300)
    assert sorted(tuple(row[key] for key in ("member", "chrom", "pos", "end", "depth"))
                  for row in observed["alignment_depth"]) == sorted(expected)
    assert len({row["member"] for row in observed["alignment_depth"]}) == 2
    assert observed["structural_observations"][0]["event_type"] == "DEL"


def test_failed_registry_pin_releases_only_the_uncommitted_output(tmp_path, monkeypatch):
    old = registered_snapshot(tmp_path)
    before = context.load_registry()

    def refuse_pin(*_):
        raise ValueError("registration failed")

    monkeypatch.setattr("genomi.runtime.context.agi_migration._register_agi_revision", refuse_pin)
    assert migrate(old)["status"] == "blocked"
    assert context.load_registry() == before
    assert list(Path(old["agi_path"]).parent.glob("*.sqlite")) == [Path(old["agi_path"])]


def test_failed_installation_before_commit_removes_only_new_artifact(tmp_path, monkeypatch):
    old = registered_snapshot(tmp_path)
    before = context.load_registry()
    original = Path(old["agi_path"])
    write = storage.atomic_write_private_json

    def refuse_intent(path, *args, **kwargs):
        if path == storage._authority_transaction_path(None):
            raise OSError("insufficient space")
        return write(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "atomic_write_private_json", refuse_intent)
        assert migrate(old)["reason"] == "agi_storage_unavailable"
    assert context.load_registry() == before
    assert set(original.parent.glob("*.sqlite")) == {original}
    assert migrate(old)["migration"] == "migrated"
    assert set(original.parent.glob("*.sqlite")) == {original, Path(context.active_agi_record()["agi_path"])}


@pytest.mark.parametrize("include_reference", [True, False])
def test_logical_counts_survive_coalesced_runs_and_variant_only_builds(tmp_path, include_reference):
    from genomi.active_genome_index.active_genome_index import connect_existing, create_active_genome_index

    raw, build = tmp_path / "input.vcf", tmp_path / "source.sqlite"
    raw.write_text(
        "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
        "1\t1\trs1\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:30:40\n"
        "1\t2\t.\tA\t<NON_REF>\t.\tPASS\tEND=10\tGT:DP:GQ\t0/0:30:40\n"
        "1\t11\t.\tA\t<NON_REF>\t.\tPASS\tEND=22\tGT:DP:GQ\t0/0:30:40\n"
        "1\t23\t.\tC\tT\t.\tPASS\t.\tGT:DP:GQ\t./.:0:0\n"
    )
    create_active_genome_index(raw, build, include_reference=include_reference, parallel_workers=1)
    with connect_existing(build) as db:
        db.execute("drop index records_span_idx")
    old = context.set_active_agi_from_source(raw, agi_path=build, status="parsed", grant_access=True)
    raw.unlink()
    build.unlink()
    assert migrate(old)["verified"]["records"] == (3 if include_reference else 1)
    agi = reader(context.active_agi_record())
    assert agi.summary()["stats"]["total_records"] == 4
    assert agi.classify_site_calls([("1", 15)])[0]["state"] == ("called" if include_reference else "no_record")


@pytest.mark.parametrize("fmt", ["23andme", "ancestrydna", "myheritage", "ftdna", "livingdna", "genome"])
def test_vendor_arrays_and_genome_bundle_repair_preserves_assay_scope(tmp_path, fmt):
    from genomi.active_genome_index.active_genome_index import connect_existing
    from genomi.active_genome_index.source_intake import parse_source
    from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin

    cases = ActiveGenomeIndexContractFixtureMixin()._source_cases()
    write = next(w for case, kind, w in cases if kind == fmt and (case.endswith("_zip") or case == "genome"))
    raw = write(tmp_path / "input")
    result = parse_source(raw, genome_build="GRCh37")
    build = Path(result["outputs"]["agi_path"])
    with connect_existing(build) as db:
        db.execute("drop index records_region_idx")
    old = context.set_active_agi_from_source(raw, status="parsed", operation_result=result, grant_access=True)
    raw.rename(tmp_path / "offline")
    build.unlink()
    assert migrate(old)["migration"] == "migrated"
    agi = reader(context.active_agi_record())
    states = [row["state"] for row in agi.classify_site_calls([("1", 100), ("1", 101)])]
    assert states == ["low_quality_call" if fmt == "genome" else "called", "no_record"]


@pytest.mark.parametrize("version", [9, 10, 11, 12])
def test_upgrade_recomputes_individual_depth_from_retained_format(tmp_path, version):
    def edit(db):
        db.execute("""update records set info='DP=979', format='GT:GQ',
                      sample='0/1:43', depth=979 where pos=20""")

    old = registered_snapshot(tmp_path, version=version, edit=edit)
    assert migrate(old)["migration"] == "migrated"
    upgraded = reader(context.active_agi_record())
    call = upgraded.resolve_locus_genotype("1", 20, "A", "G")
    assert (call["support_status"], call["sample_observation"]["depth"]) == ("unknown", None)
    assert upgraded.query_rsid("rs20")[0]["info_raw"] == "DP=979"
    assert upgraded.resolve_locus_genotype("1", 25, "A", "T")["sample_observation"]["depth"] == 26
    assert compute_agi_artifact_sha256(old["agi_path"]) == old["agi_artifact_sha256"]


def test_upgrade_keeps_measured_primary_depth_and_repairs_supplement(tmp_path):
    # Part ordering depends on the serialized database sizes.
    def edit(db):
        db.execute("""update records set format='GT:AD:GQ',sample='0/1:10,20:60',info='DP=780'
                      where pos not in (select pos from agi_supplement)""")
        for table in ("records", "agi_supplement"):
            db.execute(f"""update {table} set format='GT:GQ',sample='0/1:60',depth=423,info='DP=423'
                          where pos in (select pos from agi_supplement)""")

    old = registered_group(tmp_path, version=12, edit=edit, extra_calls=(
        "1 280 rs280 A C . PASS . GT:DP:GQ 0/1:30:60",
    ))
    assert migrate(old)["migration"] == "migrated"
    agi = reader(context.active_agi_record())
    observation, = agi.multi_evidence("1", 201, 280)["supplemental_calls"]
    for pos in (201, 280):
        assert agi.query_rsid(f"rs{pos}")[0]["depth"] == (None if pos == observation["pos"] else 30)
    assert (observation["genotype"], observation["depth"]) == ("0/1", None)
    assert compute_agi_artifact_sha256(old["agi_path"]) == old["agi_artifact_sha256"]


def test_invalid_historical_quality_cannot_support_an_upgraded_call(tmp_path):
    def edit(db):
        db.execute("""update records set sample='0/1:32:4294967315:14,18',
                      genotype_quality=4294967315 where pos=20""")

    old = registered_snapshot(tmp_path, version=12, edit=edit)
    assert migrate(old)["migration"] == "migrated"
    upgraded = reader(context.active_agi_record())
    value = upgraded.resolve_locus_genotype("1", 20, "A", "G")
    assert value["support_status"] == "unknown"
    assert value["sample_observation"]["depth"] == 32
    assert value["sample_observation"]["genotype_quality"] is None


def test_duplicate_format_blocks_upgrade_without_changing_the_selected_revision(tmp_path):
    def edit(db):
        db.execute("update records set format='GT:DP:GQ:DP',sample='0/1:1:43:32' where pos=20")

    old = registered_snapshot(tmp_path, version=12, edit=edit)
    result = migrate(old)
    assert (result["status"], result["reason"]) == ("blocked", "invalid_agi_sample_format")
    assert context.active_agi_record()["agi_snapshot_id"] == old["agi_snapshot_id"]
    assert compute_agi_artifact_sha256(old["agi_path"]) == old["agi_artifact_sha256"]
