"""A saved lookup follows only the ClinVar assertions read for its original targets."""

import gzip
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from genomi.capabilities.variant.variant_lookup.clinvar_revision import ClinVarRecheck, reading_digest
from genomi.evidence import build_clinvar_rsid_index, import_clinvar_vcf
from genomi.evidence.store.clinvar_compaction import bind_installed_clinvar
from genomi.operations import call_operation
from genomi.runtime import context
from genomi.runtime.libraries import manager
from genomi.runtime.sqlite_support import connect_sqlite
from tests.test_multi_intake import vcf

ALLELE = {"chrom": "chr1", "pos": 23, "ref": "a", "alt": "g"}
RSID = {"rsid": "rs42"}
CHANGED = "clinvar_evidence_changed"
UNVERIFIED = "clinvar_evidence_unverified"

FIRST = (
    "1\t23\t9001\tA\tG\t.\t.\tRS=42;ALLELEID=7;CLNSIG=Conflicting_interpretations_of_pathogenicity|protective;"
    "CLNREVSTAT=criteria_provided,_conflicting_interpretations;CLNDN=One|Two;GENEINFO=ONE:1|TWO:2\n"
)
SECOND = "1\t23\t9002\tA\tT\t.\t.\tRS=43;CLNSIG=Uncertain_significance\n"
IDS = "MedGen:C000001,MONDO:MONDO:123|MedGen:C000003"
IDENTIFIED = FIRST.rstrip() + f";CLNDISDB={IDS};CLNHGVS=NC_000001.10:g.23A>G;UNRELATED=extra\n"
LOOKUPS = (
    (ALLELE, "clinvar_by_allele"),
    (RSID, "clinvar_by_rsid"),
    ({"chrom": "1", "pos": 23}, "clinvar_by_locus"),
    ({"region": "1:23-23"}, "clinvar_by_locus"),
)


def release(rows, date="20260101"):
    return (
        f"##fileformat=VCFv4.2\n##reference=GRCh37\n##fileDate={date}\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n" + rows
    )


def replace_import(agi, rows):
    source = Path(manager.status("clinvar-grch37")["required_paths"][0])
    source.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(source, "wt") as handle:
        handle.write(release(rows))
    import_clinvar_vcf(source, agi["evidence_db"], genome_build="GRCh37", force=True)
    build_clinvar_rsid_index(agi["evidence_db"])


@pytest.fixture
def agi(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "synthetic")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    monkeypatch.delenv("GENOMI_SHARED_EVIDENCE_DB", raising=False)
    sample = vcf("sample.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60", build="GRCh37")
    call_operation("genomi.parse_source", {"source": sample["path"]})
    approved = context.active_agi_record()
    replace_import(approved, FIRST + SECOND)
    return approved


@pytest.mark.parametrize(("old", "new"), [
    ("MedGen:C000001", "MedGen:C000002"),
    ("One|Two", "Two|One"),  # Same labels and identifiers, different pairing.
    ("ONE:1", "ONE:9"),
    ("NC_000001.10", "NC_000001.11"),
])
def test_recheck_tracks_individual_source_identities(agi, old, new):
    replace_import(agi, IDENTIFIED)
    readings = [(params, call_operation("variant.resolve", params)) for params, _ in LOOKUPS]
    replace_import(agi, IDENTIFIED.replace(old, new))
    recheck = ClinVarRecheck(agi)
    assert [recheck.check(p, reading_digest(p, result)) for p, result in readings] == [CHANGED] * len(readings)


def test_condition_groups_survive_public_index_projection_and_reordering(agi):
    replace_import(agi, IDENTIFIED)
    saved = []
    for params, section in LOOKUPS:
        result = call_operation("variant.resolve", params)
        row, = result["public_context"][section]
        assert row["condition_identifiers"] == IDS
        assert row.keys().isdisjoint({"raw_info_json", "source_path", "info"})
        saved.append((params, reading_digest(params, result)))
    reordered = (IDENTIFIED.replace("One|Two", "Two|One")
                 .replace(IDS, "MedGen:C000003|MONDO:123,MedGen:C000001")
                 .replace("ONE:1|TWO:2", "TWO:2|one:001")
                 .replace("UNRELATED=extra", "UNRELATED=metadata"))
    replace_import(agi, reordered)
    manager.materialize_clinvar_index("GRCh37")
    recheck = ClinVarRecheck(agi)
    assert all(recheck.check(*item) is None for item in saved)


def test_sparse_reference_still_returns_its_available_assertions(agi):
    with connect_sqlite(agi["evidence_db"]) as db:
        db.execute("alter table clinvar_variants drop column raw_info_json")
    for params, section in LOOKUPS:
        result = call_operation("variant.resolve", params)
        assert result["public_context"][section][0]["clinvar_id"] == "9001"


def test_unreadable_info_cannot_establish_a_changed_condition(agi):
    replace_import(agi, IDENTIFIED)
    digest = reading_digest(ALLELE, call_operation("variant.resolve", ALLELE))
    assert digest
    with connect_sqlite(agi["evidence_db"]) as db:
        db.execute("update clinvar_variants set raw_info_json = '{'")
    assert ClinVarRecheck(agi).check(ALLELE, digest) == UNVERIFIED


def test_recheck_reuses_original_build_targets_and_result_limit(agi):
    queries = (ALLELE, RSID, {"query": "chr1:23 A>G"}, {"region": "1:23-23"}, {"chrom": "1", "pos": 23, "limit": 1})
    readings = [(params, call_operation("variant.resolve", params)) for params in queries]
    # Only the other ALT at this site changes. Establish baselines *after* replacing
    # the release to prove that the actual returned records supply every digest.
    replace_import(agi, FIRST + SECOND.replace("Uncertain_significance", "Pathogenic"))
    saved = [(params, reading_digest(params, result)) for params, result in readings]
    assert all(re.fullmatch("[a-f0-9]{64}", digest) for _, digest in saved)
    with patch.object(manager, "installed_clinvar_digest", wraps=manager.installed_clinvar_digest) as select:
        recheck = ClinVarRecheck(agi)
        assert [recheck.check(params, digest) for params, digest in saved] == [None, None, None, CHANGED, None]
        select.assert_called_once_with("GRCh37")

    replace_import(agi, FIRST.replace("Conflicting_interpretations_of_pathogenicity", "Pathogenic") + SECOND)
    recheck = ClinVarRecheck(agi)
    assert all(recheck.check(params, digest) == CHANGED for params, digest in saved)


def test_verified_release_preserves_equivalent_facts_and_reports_real_changes(agi):
    queries = [RSID, {"query": "rs42 rs43"}, {"region": "1:23-23"}]
    saved = [(params, reading_digest(params, call_operation("variant.resolve", params))) for params in queries]
    path = Path(manager.status("clinvar-grch37")["required_paths"][0])
    path.parent.mkdir(parents=True, exist_ok=True)
    equivalent = (FIRST.replace("1\t23", "chr1\t23")
                  .replace("Conflicting_interpretations_of_pathogenicity|protective",
                           "protective|Conflicting_classifications_of_pathogenicity")
                  .replace("conflicting_interpretations", "conflicting_classifications")
                  .replace("One|Two", "Two|One").replace("ONE:1|TWO:2", "TWO:2|ONE:1"))
    for rows, expected in (
        (equivalent, None),
        (equivalent.replace("criteria_provided,_conflicting_classifications", "reviewed_by_expert_panel"), CHANGED),
        (equivalent.replace("Two|One", "Two"), CHANGED),
        (equivalent.replace("ONE:1", "OTHER:3"), CHANGED),
    ):
        with gzip.open(path, "wt") as handle:
            handle.write(release(SECOND + rows, date="20260202"))
        # A newer VCF by itself cannot answer the indexed query.
        assert ClinVarRecheck(agi).check(*saved[0]) == UNVERIFIED
        manager.materialize_clinvar_index("GRCh37")
        recheck = ClinVarRecheck(agi)
        assert all(recheck.check(*item) == expected for item in saved)

    index = manager.clinvar_index_path("GRCh37", manager.installed_clinvar_digest("GRCh37"))
    index.with_suffix(".sqlite.sha256").write_text("0" * 64)
    assert ClinVarRecheck(agi).check(*saved[0]) == UNVERIFIED


def test_a_matching_date_alone_or_partial_import_does_not_verify_a_release(agi):
    digest = reading_digest(ALLELE, call_operation("variant.resolve", ALLELE))
    library = Path(manager.status("clinvar-grch37")["required_paths"][0])
    with gzip.open(library, "wt") as handle:
        handle.write(release(FIRST.replace("protective", "risk_factor") + SECOND))
    assert ClinVarRecheck(agi).check(ALLELE, digest) == UNVERIFIED
    import_clinvar_vcf(library, agi["evidence_db"], genome_build="GRCh37", max_records=1, force=True)
    assert ClinVarRecheck(agi).check(ALLELE, digest) == UNVERIFIED


def test_a_pinned_index_alone_cannot_establish_current_evidence(agi):
    bind_installed_clinvar(Path(agi["evidence_db"]), "GRCh37")
    digest = reading_digest(ALLELE, call_operation("variant.resolve", ALLELE))
    library = Path(manager.status("clinvar-grch37")["required_paths"][0])
    offline = library.rename(library.with_suffix(".offline"))
    assert ClinVarRecheck(agi).check(ALLELE, digest) == UNVERIFIED
    offline.rename(library)
    assert ClinVarRecheck(agi).check(ALLELE, digest) is None


def test_only_a_complete_verified_search_can_establish_a_removed_match(agi):
    result = call_operation("variant.resolve", ALLELE)
    digest = reading_digest(ALLELE, result)
    assert digest
    public = call_operation("variant.resolve", {**ALLELE, "include_active_genome_index": False})
    assert reading_digest(ALLELE, public) is None
    assert reading_digest(ALLELE, {**result, "status": "in_progress"}) is None
    for option in ({"db": "explicit.sqlite"}, {"shared_db": "custom.sqlite"}, {"include_known_active_genome_indexes": True}):
        assert reading_digest({**ALLELE, **option}, result) is None
    with patch.object(manager, "installed_clinvar_digest", side_effect=AssertionError("unexpected store access")):
        recheck = ClinVarRecheck(agi)
        for option in ({"db": "explicit.sqlite"}, {"shared_db": "custom.sqlite"}, {"agi_id": "other"}, {"genome_build": "GRCh38"}):
            assert recheck.check({**ALLELE, **option}, digest) == UNVERIFIED
        assert recheck.check(ALLELE, "invalid") == UNVERIFIED
        assert recheck.check({}, digest) == UNVERIFIED

    replace_import(agi, SECOND)
    empty = reading_digest(ALLELE, call_operation("variant.resolve", ALLELE))
    assert empty and ClinVarRecheck(agi).check(ALLELE, empty) is None
    assert ClinVarRecheck(agi).check(ALLELE, digest) == CHANGED
    Path(agi["evidence_db"]).write_bytes(b"unreadable")
    assert ClinVarRecheck(agi).check(ALLELE, digest) == UNVERIFIED
    assert ClinVarRecheck(agi).check(ALLELE, empty) == UNVERIFIED


def test_incomplete_negative_lookup_is_never_a_verified_baseline(agi):
    def check_incomplete(params):
        options = {"db": str(agi["evidence_db"]), "genome_build": "GRCh37", "include_active_genome_index": False}
        public = call_operation("variant.resolve", {**params, **options})["evidence_envelope"]
        assert public["finding_state"] == "not_assessed"
        assert "clinvar" in public["coverage"]["unavailable_sources"]
        personal = call_operation("variant.resolve", params)
        assert reading_digest(params, personal) is None
        assert "clinvar" in personal["evidence_envelope"]["coverage"]["unavailable_sources"]

    earlier = reading_digest(RSID, call_operation("variant.resolve", RSID))
    missing = {**ALLELE, "alt": "C"}
    complete = reading_digest(missing, call_operation("variant.resolve", missing))
    assert complete and ClinVarRecheck(agi).check(missing, complete) is None
    source = Path(manager.status("clinvar-grch37")["required_paths"][0])
    import_clinvar_vcf(source, agi["evidence_db"], genome_build="GRCh37", max_records=1, force=True)
    assert ClinVarRecheck(agi).check(missing, complete) == UNVERIFIED
    check_incomplete(missing)
    import_clinvar_vcf(source, agi["evidence_db"], genome_build="GRCh37", force=True)
    assert ClinVarRecheck(agi).check(RSID, earlier) == UNVERIFIED
    check_incomplete(RSID)
    build_clinvar_rsid_index(agi["evidence_db"])
    assert ClinVarRecheck(agi).check(RSID, earlier) is None
