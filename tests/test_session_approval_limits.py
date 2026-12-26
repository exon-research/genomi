"""A person can limit what one chat's approval lets Genomi read and send."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from genomi.operations import OperationError, call_operation
from genomi.operations.registry import table
from tests.test_multi_intake import vcf


@pytest.fixture
def genome(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.setenv("GENOMI_SESSION_ID", "limited-chat")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    source = vcf(
        "patient.vcf",
        "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60",
        "1 99 rs7 C T . PASS . GT:DP:GQ 1/1:30:60",
    )["path"]
    return call_operation("genomi.parse_source", {"source": source})["active_genome_index"]["agi_id"]


def approve(**limits):
    return call_operation("active_genome_index.approve_access", {"approved_by_user": True, **limits})


def refused(name, params):
    with pytest.raises(OperationError) as raised:
        call_operation(name, params)
    return raised.value


def test_approval_for_named_variants_reads_only_those_variants(genome):
    whole = {rsid: call_operation("variant.resolve", {"rsid": rsid})["sample_context"] for rsid in ("rs42", "rs7")}
    call_operation("active_genome_index.revoke_access", {"agi_id": genome})
    without_genome = call_operation("variant.resolve", {"rsid": "rs7"})["sample_context"]
    assert without_genome != whole["rs7"]

    granted = approve(read_targets={"rsids": ["RS42"], "genes": ["brca2"]})["active_genome_index_access"]
    assert granted["read_targets"] == {"genes": ["BRCA2"], "rsids": ["rs42"], "alleles": []}
    assert call_operation("genomi.describe_context")["active_genome_index_access"]["read_targets"] == granted["read_targets"]

    named = call_operation("variant.resolve", {"rsid": "rs42"})
    assert named["sample_context"] == whole["rs42"]
    assert "genome_not_read" not in named

    # A variant outside the approval is answered from public sources, as in a chat with no genome.
    other = call_operation("variant.resolve", {"rsid": "rs7"})
    assert other["sample_context"] == without_genome
    assert other["genome_not_read"] == {"reason": "outside_approved_read_targets", "read_targets": granted["read_targets"]}
    # Naming an approved variant does not open a wider read in the same call.
    widened = call_operation("variant.resolve", {"rsid": "rs42", "region": "1:1-200"})
    assert widened["genome_not_read"]["reason"] == "outside_approved_read_targets"

    # Reads of the whole genome are refused, directly and through genomi.invoke.
    for name, params in (
        ("active_genome_index.summarize", {}),
        ("active_genome_index.join_sites", {"sites": "panel.tsv", "genome_build": "GRCh38", "output": "rows.jsonl"}),
        ("active_genome_index.query_records", {"regions": ["1:23"]}),
        ("genomi.invoke", {"tool": "active_genome_index.query_records", "params": {"regions": ["1:23"]}}),
        ("genomi.invoke", {"tool": "active_genome_index.summarize", "params": {}}),
        ("variant.find_gene_variants", {"genes": ["BRCA2", "TP53"]}),
        ("active_genome_index.export_backup", {"agi_snapshot_id": "agi-snapshot-sha256-" + "0" * 64, "destination": "out.agi", "confirmed_by_user": True}),
    ):
        error = refused(name, params)
        assert error.code == "outside_approved_read_targets", name
        assert error.details["read_targets"] == granted["read_targets"]
        assert error.details["operations_within_read_targets"] == ["variant.find_gene_variants", "variant.resolve"]

    # The genome's journal stays open, and a new approval without targets covers the whole genome again.
    call_operation("journal.append_entry", {"scope": "genome", "entry_type": "plan", "content": "Check rs42 only."})
    assert "read_targets" not in approve()["active_genome_index_access"]
    assert call_operation("variant.resolve", {"rsid": "rs7"})["sample_context"] == whole["rs7"]
    assert "stats" in call_operation("active_genome_index.summarize", {})["active_genome_index"]


@pytest.mark.parametrize("read_targets", [
    {},
    {"genes": []},
    {"genes": [f"GENE{number}" for number in range(11)]},
    {"rsids": ["42"]},
    {"rsids": [f"rs{number}" for number in range(1, 102)]},
    {"regions": ["1:1-200"]},
    {"alleles": [{"chrom": "1", "pos": 23, "ref": "A"}]},
    {"alleles": [{"chrom": "1", "pos": "23", "ref": "A", "alt": "G"}]},
    {"alleles": [{"chrom": "99", "pos": 23, "ref": "A", "alt": "G"}]},
    {"alleles": [{"chrom": "1", "pos": 2**70, "ref": "A", "alt": "G"}]},
    "BRCA2",
])
def test_read_targets_are_a_bounded_list_of_genes_and_rsids(genome, read_targets):
    assert refused("active_genome_index.approve_access", {"approved_by_user": True, "read_targets": read_targets}).code == "invalid_params"
    assert "read_targets" not in call_operation("genomi.describe_context")["active_genome_index_access"]


def test_approval_for_an_exact_allele_reads_only_that_allele(genome):
    allele = {"chrom": "1", "pos": 23, "ref": "A", "alt": "G"}
    whole = call_operation("variant.resolve", allele)["sample_context"]
    granted = approve(read_targets={"alleles": [{**allele, "chrom": "chr1", "ref": "a"}]})["active_genome_index_access"]
    assert granted["read_targets"] == {"genes": [], "rsids": [], "alleles": [allele]}

    named = call_operation("variant.resolve", allele)
    assert named["sample_context"] == whole
    assert "genome_not_read" not in named
    for outside in (
        {"chrom": "1", "pos": 99, "ref": "C", "alt": "T"},
        {**allele, "alt": "T"},
        {"rsid": "rs42"},
        {**allele, "limit": 201},
    ):
        assert call_operation("variant.resolve", outside)["genome_not_read"]["reason"] == "outside_approved_read_targets"
    assert refused(
        "active_genome_index.classify_genotype_support", allele
    ).code == "outside_approved_read_targets"
    assert refused(
        "active_genome_index.classify_genotype_support", {"alleles": [allele]}
    ).code == "outside_approved_read_targets"
    mitochondrial = approve(read_targets={"alleles": [{"chrom": "chrM", "pos": 3243, "ref": "A", "alt": "G"}]})
    assert mitochondrial["active_genome_index_access"]["read_targets"]["alleles"][0]["chrom"] == "MT"
    assert "genome_not_read" not in call_operation("variant.resolve", {"chrom": "MT", "pos": 3243, "ref": "A", "alt": "G"})


@pytest.fixture
def same_site(genome):
    source = vcf(
        "same-site.vcf",
        "1 20 rs111 A C . PASS . GT:DP:GQ 0|1:29:90",
        "1 20 rs333 A T . PASS . GT:DP:GQ 1|1:40:80",
        "1 50 . A <NON_REF> . PASS END=70 GT:DP:GQ 0/0:35:80",
    )["path"]
    call_operation("genomi.parse_source", {"source": source})


def test_named_allele_returns_direct_records_without_other_calls_at_the_site(same_site):
    named = {"chrom": "1", "pos": 20, "ref": "A", "alt": "C"}
    covered = {**named, "pos": 60}
    approve(read_targets={"alleles": [named, covered]})

    result = call_operation("variant.resolve", named)
    (record,) = result["sample_context"]["matches"]
    assert (record["id"], record["genotype"], record["depth"]) == ("rs111", "0|1", 29)
    assert result["support_context"]["genotype_support"] == []
    assert result["target_inventory"]["has_genotype_support"] is False
    assert result["evidence_envelope"]["observations"]["support_record_count"] == 0
    assert call_operation("variant.resolve", covered)["sample_context"]["matches"] == []

    approve()
    (support,) = call_operation("variant.resolve", named)["support_context"]["genotype_support"]
    assert support["site_observation"]["observed_genotypes"] == ["A/C", "T/T"]
    (block,) = call_operation("variant.resolve", covered)["sample_context"]["matches"]
    assert block["record_kind"] == "reference_block"


def test_public_rsid_coordinates_do_not_expand_a_named_genome_read(same_site):
    from genomi.evidence import build_clinvar_rsid_index, import_clinvar_vcf
    from genomi.runtime import context

    public = Path("clinvar.vcf")
    public.write_text(
        "##fileformat=VCFv4.2\n##reference=GRCh38\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
        "1\t20\t111\tA\tC\t.\t.\tALLELEID=111;RS=111\n"
    )
    evidence = context.active_agi_record()["evidence_db"]
    import_clinvar_vcf(public, evidence)
    build_clinvar_rsid_index(evidence)
    approve(read_targets={"rsids": ["rs111"]})
    limited = call_operation("variant.resolve", {"rsid": "rs111"})
    assert [r["id"] for r in limited["sample_context"]["matches"]] == ["rs111"]
    assert limited["public_context"]["clinvar_by_rsid"][0]["pos"] == 20

    approve()
    whole = call_operation("variant.resolve", {"rsid": "rs111"})
    assert [r["id"] for r in whole["sample_context"]["matches"]] == ["rs111", "rs333"]


def test_named_allele_does_not_include_a_cached_prediction_for_a_different_allele(genome):
    from genomi.runtime.libraries import manager

    scores = Path("scores.tsv")
    scores.write_text("#chr\tpos\tref\talt\traw\tphred\nchr1\t23\tA\tG\t2.1\t25\n")
    manager.refresh("alphagenome-avi-grch38", alphagenome_avi=str(scores), alphagenome_avi_version="synthetic")
    call_operation("variant.match_effect_predictions", {})
    target = {"chrom": "1", "pos": 23, "ref": "A", "alt": "C"}
    approve(read_targets={"alleles": [target]})
    limited = call_operation("variant.resolve", target)
    assert limited.get("personal_effect_predictions", []) == []
    assert limited["sample_context"]["matches"] == []

    approve()
    whole = call_operation("variant.resolve", target)
    assert whole["personal_effect_predictions"][0]["records"][0]["alt"] == "G"


def second_genome():
    source = vcf("other.vcf", "2 50 rs99 G A . PASS . GT:DP:GQ 0/1:30:60", sample="other")["path"]
    return call_operation("genomi.parse_source", {"source": source, "user_nickname": "Bob"})["active_genome_index"]["agi_id"]


def test_read_targets_limit_every_genome_read_in_the_session_until_the_next_approval(genome):
    from genomi.runtime import context as runtime_context

    targets = {"genes": [], "rsids": ["rs42"], "alleles": []}
    approve(read_targets={"rsids": ["rs42"]})
    agi_path = runtime_context.find_agi(genome)["agi_path"]
    source = runtime_context.find_agi(genome)["agi_intake_source_path"]

    def limited():
        assert call_operation("genomi.describe_context")["active_genome_index_access"]["read_targets"] == targets
        for name, params in (
            ("variant.resolve", {"rsid": "rs7", "agi_id": genome}),
            ("active_genome_index.summarize", {"agi_id": genome}),
            ("active_genome_index.summarize", {"agi_path": agi_path}),
            ("active_genome_index.classify_genotype_support", {"chrom": "1", "pos": 99, "ref": "C", "alt": "T", "agi_path": agi_path}),
        ):
            assert refused(name, params).code == "outside_approved_read_targets", name

    limited()
    # None of these is the person's approval, so none lifts the limit.
    call_operation("genomi.parse_source", {"source": source})
    limited()
    call_operation("active_genome_index.assign_user_genome", {"nickname": "Default user", "source": source})
    limited()
    second_genome()
    limited()
    call_operation("active_genome_index.select_user", {"nickname": "Default user"})
    call_operation("active_genome_index.revoke_access", {})
    call_operation("genomi.parse_source", {"source": source})
    limited()

    widened = approve(confirm_public_lookups=True)
    assert widened["session_limits_removed"] == ["read_targets"]
    assert "stats" in call_operation("active_genome_index.summarize", {})["active_genome_index"]
    assert approve(read_targets={"rsids": ["rs42"]})["session_limits_removed"] == ["public_lookups"]
    assert "session_limits_removed" not in approve(read_targets={"rsids": ["rs42"]}, confirm_public_lookups=True)


def test_under_read_targets_a_path_to_stored_genome_evidence_is_not_read(genome):
    from genomi.runtime import context as runtime_context

    evidence_db = runtime_context.active_agi_record()["evidence_db"]
    target = {"target_type": "gene", "gene": "SYNTHX"}
    call_operation("research.record", {"scope": "private", "payload": {
        "scope": "private", "target": {"type": "gene", "gene": "SYNTHX"},
        "source": {"title": "Synthetic", "url": "https://example.test/p"},
        "finding": {"text": "sample genotype at rs7 is T/T"},
    }})
    assert "rs7 is T/T" in str(call_operation("research.query", {**target, "scope": "private", "db": evidence_db}))

    approve(read_targets={"rsids": ["rs42"]})
    for name, params in (
        ("research.query", {**target, "scope": "private", "db": evidence_db}),
        ("research.search", {"query": "genotype", "scope": "private", "db": evidence_db}),
        ("research.build_target_packet", {**target, "db": evidence_db}),
        ("variant.gather_gene_context", {"gene": "SYNTHX", "db": evidence_db}),
        ("variant.gather_gene_context", {"gene": "SYNTHX", "matches": evidence_db}),
    ):
        assert refused(name, params).code == "outside_approved_read_targets", name


def test_pharmcat_results_kept_with_a_genome_need_that_genomes_approval(genome):
    from genomi.runtime import context as runtime_context

    output_dir = Path(runtime_context.active_agi_record()["agi_path"]).parent / "pharmcat"
    output_dir.mkdir()
    (output_dir / "sample.report.json").write_text("{}")
    imported = {"output_dir": str(output_dir)}
    assert call_operation("pharmacogenomics.import_pharmcat_artifacts", imported)["artifacts"]["file_count"] == 1
    approve(read_targets={"rsids": ["rs42"]})
    assert refused("pharmacogenomics.import_pharmcat_artifacts", imported).code == "outside_approved_read_targets"
    approve()
    call_operation("active_genome_index.revoke_access", {})
    assert refused("pharmacogenomics.import_pharmcat_artifacts", imported).code == "active_genome_index_approval_required"


def test_under_read_targets_the_journal_keeps_earlier_genome_evidence_out_of_view(genome):
    call_operation("journal.append_entry", {
        "scope": "genome", "entry_type": "observation", "content": "Recorded the rs7 call.",
        "evidence_links": [{"operation": "variant.resolve", "evidence_id": "rs7-call", "linked_payload": {"rsid": "rs7", "genotype": "T/T"}}],
    })
    assert "T/T" in str(call_operation("journal.search_entries", {"scope": "genome"}))
    approve(read_targets={"rsids": ["rs42"]})
    listed = call_operation("journal.search_entries", {"scope": "genome"})
    assert listed["entries"][0]["content"] == "Recorded the rs7 call."
    assert "T/T" not in str(listed)
    assert refused(
        "journal.export_memory", {"scope": "genome", "include_private_evidence": True}
    ).code == "active_genome_index_approval_required"


@pytest.fixture
def lookups(monkeypatch):
    sent: list[dict] = []

    def lookup(params):
        sent.append(params)
        return {"status": "completed", "frequency": 0.01}

    frequency = table.get_operation("gnomad.fetch_population_frequency")
    monkeypatch.setitem(
        table._OPERATION_BY_NAME, frequency.name, dataclasses.replace(frequency, implementation=lookup)
    )
    return sent


def test_each_public_lookup_waits_for_the_person_to_approve_that_exact_request(genome, lookups):
    assert approve(confirm_public_lookups=True)["active_genome_index_access"]["public_lookups"] == "confirm_each"
    request = {"chrom": "1", "pos": 23, "ref": "A", "alt": "G"}
    another = {"chrom": "1", "pos": 99, "ref": "C", "alt": "T"}
    held = refused("gnomad.fetch_population_frequency", request)
    assert held.code == "public_lookup_approval_required"
    lookup = held.details["public_lookup"]
    assert lookup["operation"] == "gnomad.fetch_population_frequency"
    assert lookup["params"] == request
    assert lookup["sources"] == ["gnomad_api"]
    assert held.details["next_actions"] == [{
        "action": "ask_user_to_approve_this_public_lookup",
        "operation": "active_genome_index.approve_access",
        "params": {"approved_by_user": True, "public_lookup_request_sha256": lookup["request_sha256"]},
    }]
    through_invoke = refused("genomi.invoke", {"tool": "gnomad.fetch_population_frequency", "params": request})
    assert through_invoke.details["public_lookup"]["request_sha256"] == lookup["request_sha256"]
    assert lookups == []

    assert refused("active_genome_index.approve_access", {
        "approved_by_user": True, "public_lookup_request_sha256": "0" * 64,
    }).code == "public_lookup_request_not_found"
    assert refused("active_genome_index.approve_access", {
        "approved_by_user": False, "public_lookup_request_sha256": lookup["request_sha256"],
    }).code == "approval_required"
    approved = call_operation("active_genome_index.approve_access", {
        "approved_by_user": True, "public_lookup_request_sha256": lookup["request_sha256"],
    })
    assert approved["approved_public_lookup"] == lookup

    assert call_operation("gnomad.fetch_population_frequency", request)["frequency"] == 0.01
    assert lookups == [request]
    # The approval covered one run of that request; another variant is another request.
    assert refused("gnomad.fetch_population_frequency", request).code == "public_lookup_approval_required"
    assert refused("gnomad.fetch_population_frequency", another).code == "public_lookup_approval_required"
    assert lookups == [request]
    # Local operations are never held.
    assert "stats" in call_operation("active_genome_index.summarize", {})["active_genome_index"]


def test_public_lookups_stay_held_until_the_person_changes_that(genome, lookups):
    from genomi.runtime import context as runtime_context

    source = runtime_context.find_agi(genome)["agi_intake_source_path"]
    approve(confirm_public_lookups=True)
    request = {"chrom": "1", "pos": 23, "ref": "A", "alt": "G"}
    for name, params in (
        ("active_genome_index.revoke_access", {}),
        ("active_genome_index.clear_selection", {}),
        ("genomi.parse_source", {"source": source}),
    ):
        call_operation(name, params)
        assert refused("gnomad.fetch_population_frequency", request).code == "public_lookup_approval_required", name
    assert lookups == []
    # Genomi keeps the latest requests waiting, not every request ever made.
    for position in range(100, 140):
        refused("gnomad.fetch_population_frequency", {**request, "pos": position})
    waiting = runtime_context.load_context()["session_limits"]["public_lookups"]["pending"]
    assert len(waiting) == 20

    assert approve()["session_limits_removed"] == ["public_lookups"]
    assert call_operation("gnomad.fetch_population_frequency", request)["frequency"] == 0.01


def test_a_held_lookup_reaches_the_host_with_the_request_to_approve(genome):
    import json

    from genomi.interfaces import mcp

    approve(confirm_public_lookups=True)
    response = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "genomi.invoke",
        "arguments": {"tool": "pharmacogenomics.review_medication", "params": {"drug": "clopidogrel", "gene": "CYP2C19"}},
    }})
    shown = json.loads(response["result"]["content"][0]["text"])
    assert shown["error"] == "public_lookup_approval_required"
    assert shown["public_lookup"]["operation"] == "pharmacogenomics.review_medication"
    envelope = shown["evidence_envelope"]
    assert envelope["guidance"] == ["approval_required:ask_user_before_proceeding"]
    assert envelope["next_actions"][0]["params"]["public_lookup_request_sha256"] == shown["public_lookup"]["request_sha256"]


def test_under_read_targets_an_operation_that_declares_no_genome_read_still_gets_no_genome(genome, monkeypatch):
    from genomi.runtime import context as runtime_context

    def reads_the_genome_undeclared(params):
        return {"status": "completed", "genome_approved": runtime_context.agi_access_approved()}

    pathway = table.get_operation("pathway.retrieve_members")
    monkeypatch.setitem(
        table._OPERATION_BY_NAME, pathway.name, dataclasses.replace(pathway, implementation=reads_the_genome_undeclared)
    )
    request = {"pathway_id_or_name": "R-HSA-70635"}
    assert call_operation("pathway.retrieve_members", request)["genome_approved"] is True
    approve(read_targets={"genes": ["BRCA2"]})
    limited = call_operation("genomi.invoke", {"tool": "pathway.retrieve_members", "params": request})
    assert limited["genome_approved"] is False
    assert "genome_not_read" not in limited
    assert call_operation("genomi.describe_context")["active_genome_index_access"]["approved"] is True


def test_tidying_the_registry_keeps_each_persons_genome_and_passes_no_approval_to_another_index(genome, monkeypatch):
    from genomi.runtime import context

    # Another person's file is saved over the same path and parsed in their own chat.
    monkeypatch.setenv("GENOMI_SESSION_ID", "another-persons-chat")
    theirs = call_operation("genomi.parse_source", {
        "source": vcf("patient.vcf", "1 77 rs77 C T . PASS . GT:DP:GQ 0/1:30:60")["path"], "user_nickname": "Someone else",
    })["active_genome_index"]["agi_id"]
    monkeypatch.setenv("GENOMI_SESSION_ID", "limited-chat")
    assert context.reconcile_current_agi_registry()["removed_count"] == 0
    assert {genome, theirs} <= set(context.load_registry()["agis"])
    assert call_operation("genomi.describe_context")["active_genome_index_access"]["agi_id"] == genome

    # A later delivery of the first person's own file replaces their earlier index in the registry.
    monkeypatch.setenv("GENOMI_SESSION_ID", "a-later-chat")
    later = call_operation("genomi.parse_source", {
        "source": vcf("patient.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 1/1:30:60")["path"], "user_nickname": "Default user",
    })["active_genome_index"]["agi_id"]
    monkeypatch.setenv("GENOMI_SESSION_ID", "limited-chat")
    registry = context.load_registry()
    registry["agis"][genome]["updated_at"] = "2000-01-01T00:00:00Z"
    context.save_registry(registry)
    removed = context.reconcile_current_agi_registry()["removed"]
    assert [(record["agi_id"], record["kept_agi_id"]) for record in removed] == [(genome, later)]
    assert theirs in context.load_registry()["agis"]
    # The first chat approved the earlier index. That approval does not open the one kept in its place.
    assert refused("active_genome_index.summarize", {}).code == "active_genome_index_approval_required"


def test_a_chat_with_no_genome_can_hold_each_public_lookup(tmp_path, monkeypatch, lookups):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "public-only-chat")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    held = approve(confirm_public_lookups=True)
    assert (held["active_agi_id"], held["active_genome_index_access"]["approved"]) == (None, False)
    assert held["active_genome_index_access"]["public_lookups"] == "confirm_each"
    request = {"chrom": "1", "pos": 23, "ref": "A", "alt": "G"}
    waiting = refused("gnomad.fetch_population_frequency", request)
    assert waiting.code == "public_lookup_approval_required"
    approve(public_lookup_request_sha256=waiting.details["public_lookup"]["request_sha256"])
    assert call_operation("gnomad.fetch_population_frequency", request)["frequency"] == 0.01
    assert lookups == [request]
    # A limit on genome reads still needs a genome to apply to.
    assert refused("active_genome_index.approve_access", {
        "approved_by_user": True, "read_targets": {"rsids": ["rs42"]},
    }).code == "missing_context"


def test_holding_public_lookups_with_no_genome_selected_keeps_the_limit_on_genome_reads(genome):
    approve(read_targets={"rsids": ["rs42"]})
    call_operation("active_genome_index.clear_selection")
    held = approve(confirm_public_lookups=True)
    assert held["active_genome_index_access"]["read_targets"]["rsids"] == ["rs42"]
    call_operation("genomi.parse_source", {"source": str(Path("patient.vcf").resolve())})
    assert refused("active_genome_index.summarize", {}).code == "outside_approved_read_targets"
    assert call_operation("variant.resolve", {"rsid": "rs7"})["genome_not_read"]["reason"] == "outside_approved_read_targets"


def test_an_index_that_belongs_to_no_profile_is_nobodys_duplicate(genome, monkeypatch):
    from genomi.runtime import context

    registry = context.load_registry()
    for user in registry["users"].values():
        user["agi_ids"] = [agi_id for agi_id in user.get("agi_ids", ()) if agi_id != genome]
    context.save_registry(registry)
    monkeypatch.setenv("GENOMI_SESSION_ID", "another-chat")
    other = call_operation("genomi.parse_source", {
        "source": vcf("patient.vcf", "1 77 rs77 C T . PASS . GT:DP:GQ 0/1:30:60")["path"],
    })["active_genome_index"]["agi_id"]
    registry = context.load_registry()
    for user in registry["users"].values():
        user["agi_ids"] = [agi_id for agi_id in user.get("agi_ids", ()) if agi_id != other]
    context.save_registry(registry)
    assert context.reconcile_current_agi_registry()["removed_count"] == 0
    assert {genome, other} <= set(context.load_registry()["agis"])


def test_an_approval_ends_when_its_index_is_removed_from_the_registry(genome, monkeypatch):
    from genomi.runtime import context

    assert call_operation("genomi.describe_context")["active_genome_index_access"]["approved"] is True
    registry = context.load_registry()
    del registry["agis"][genome]
    context.save_registry(registry)
    assert call_operation("genomi.describe_context")["active_genome_index_access"]["approved"] is False
    assert refused("journal.append_entry", {
        "scope": "genome", "entry_type": "observation", "content": "rs42 was read.",
    }).code == "active_genome_index_approval_required"


def test_the_reference_pass_finishes_only_an_index_this_chat_may_read(genome, tmp_path, monkeypatch):
    from genomi.runtime import context

    made_up = tmp_path / "made" / "up" / "x.sqlite"
    assert refused("active_genome_index.build_reference_pass", {"agi_path": str(made_up)}).code == "needs_file"
    assert not made_up.parent.exists()
    note = tmp_path / "note.txt"
    note.write_text("not an index")
    assert refused("active_genome_index.build_reference_pass", {"agi_path": str(note)}).code == "invalid_params"
    own = context.find_agi(genome)["agi_path"]
    monkeypatch.setenv("GENOMI_SESSION_ID", "a-chat-that-approved-nothing")
    assert refused(
        "active_genome_index.build_reference_pass", {"agi_path": own}
    ).code == "active_genome_index_approval_required"


def test_under_read_targets_an_index_is_still_brought_up_to_date_and_an_empty_request_gets_its_own_answer(genome):
    from genomi.runtime import context

    approve(read_targets={"rsids": ["rs42"]})
    snapshot = context.find_agi(genome)["agi_snapshot_id"]
    assert call_operation("active_genome_index.migrate", {"agi_snapshot_id": snapshot})["migration"] == "already_current"
    assert refused("variant.find_gene_variants", {"genes": []}).code == "invalid_params"
    assert refused("variant.find_gene_variants", {"genes": ["TP53"]}).code == "outside_approved_read_targets"
    # A row count outside the approved bound is not a limited read.
    for limit in (0, -1, 201):
        assert call_operation("variant.resolve", {"rsid": "rs42", "limit": limit})["genome_not_read"]["reason"] == (
            "outside_approved_read_targets"
        )


def test_the_person_can_list_what_they_approved_and_which_lookups_ran_without_their_content(genome, lookups, tmp_path, monkeypatch):
    request = {"chrom": "1", "pos": 23, "ref": "A", "alt": "G"}
    assert call_operation("gnomad.fetch_population_frequency", request)["frequency"] == 0.01
    approve(read_targets={"rsids": ["rs42"], "genes": ["BRCA2"]}, confirm_public_lookups=True)
    held = refused("gnomad.fetch_population_frequency", request).details["public_lookup"]
    call_operation("active_genome_index.approve_access", {
        "approved_by_user": True, "public_lookup_request_sha256": held["request_sha256"],
    })
    # A request another limit refuses was never sent: it is not listed, and the approval is still there to use.
    assert refused("gnomad.fetch_population_frequency", {**request, "db": "elsewhere.sqlite"}).code != "public_lookup_approval_required"
    call_operation("gnomad.fetch_population_frequency", request)
    call_operation("active_genome_index.revoke_access", {})

    def listed(**params):
        events = call_operation("genomi.invoke", {"tool": "active_genome_index.list_privacy_activity", "params": params})
        return [{name: value for name, value in event.items() if name != "at"} for event in events["privacy_activity"]]

    lookup = {"operation": "gnomad.fetch_population_frequency", "sources": ["gnomad_api"], "in_this_chat": True}
    assert listed() == [
        {"kind": "genome_access_revoked", "agi_id": genome, "basis": "approval_withdrawn", "in_this_chat": True},
        {"kind": "public_lookup_run", **lookup, "approval": "this_request"},
        {"kind": "public_lookup_approved", **lookup},
        {"kind": "genome_access_approved", "agi_id": genome, "basis": "approval_given", "in_this_chat": True,
         "public_lookups": "confirm_each", "read_target_counts": {"genes": 1, "rsids": 1, "alleles": 0}},
        {"kind": "public_lookup_run", **lookup, "approval": "not_required"},
        {"kind": "genome_access_approved", "agi_id": genome, "basis": "genome_source_supplied", "in_this_chat": True},
    ]
    assert [event["kind"] for event in listed(limit=2)] == ["genome_access_revoked", "public_lookup_run"]
    # A lookup is listed before it is sent, and again if the call then fails.
    approve(agi_id=genome)
    with monkeypatch.context() as patch:
        operation = table.get_operation("gnomad.fetch_population_frequency")

        def unavailable(params):
            raise OperationError("source_unavailable", "gnomAD did not answer.")

        patch.setitem(table._OPERATION_BY_NAME, operation.name, dataclasses.replace(operation, implementation=unavailable))
        assert refused("gnomad.fetch_population_frequency", request).code == "source_unavailable"
    assert listed(limit=2) == [
        {"kind": "public_lookup_failed", "operation": operation.name, "outcome": "source_unavailable", "in_this_chat": True},
        {"kind": "public_lookup_run", **lookup, "approval": "not_required"},
    ]
    # Clearing the selection ends an approval, and that is listed.
    call_operation("active_genome_index.clear_selection", {})
    assert listed(limit=1) == [{"kind": "genome_access_revoked", "agi_id": genome, "basis": "selection_cleared", "in_this_chat": True}]
    assert refused("active_genome_index.list_privacy_activity", {"limit": 0}).code == "invalid_params"
    # The record holds names of operations and sources: nothing asked, and nothing that gives it away.
    record = tmp_path / "home" / "privacy_activity.jsonl"
    assert record.stat().st_mode & 0o777 == 0o600
    kept = record.read_text()
    assert not any(word in kept for word in ('"pos"', '"chrom"', "rs42", "BRCA2", held["request_sha256"]))
    # A later chat sees the same events as another chat's.
    monkeypatch.setenv("GENOMI_SESSION_ID", "a-later-chat")
    assert [event["in_this_chat"] for event in listed(limit=3)] == [False, False, False]
    # Holding lookups in a chat with no genome, and removing a genome a chat may read, are listed too.
    call_operation("active_genome_index.approve_access", {"approved_by_user": True, "confirm_public_lookups": True})
    assert listed(limit=1) == [{"kind": "public_lookups_held_for_approval", "in_this_chat": True}]
    approve(agi_id=genome)
    call_operation("active_genome_index.remove", {"agi_id": genome, "confirmed_by_user": True})
    assert listed(limit=1) == [{"kind": "genome_access_revoked", "agi_id": genome, "basis": "genome_removed", "in_this_chat": True}]


def test_an_approval_from_before_a_genome_was_removed_does_not_open_it_when_it_is_added_again(genome, monkeypatch):
    assert call_operation("genomi.describe_context")["active_genome_index_access"]["approved"] is True
    monkeypatch.setenv("GENOMI_SESSION_ID", "second-chat")
    approve(agi_id=genome)
    call_operation("active_genome_index.remove", {"agi_id": genome, "confirmed_by_user": True})
    source = vcf(
        "patient.vcf",
        "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60",
        "1 99 rs7 C T . PASS . GT:DP:GQ 1/1:30:60",
    )["path"]
    assert call_operation("genomi.parse_source", {"source": source})["active_genome_index"]["agi_id"] == genome

    # The first chat approved the index that was removed, not the one the second chat added.
    monkeypatch.setenv("GENOMI_SESSION_ID", "limited-chat")
    assert call_operation("genomi.describe_context")["active_genome_index_access"]["approved"] is False
    approve(agi_id=genome)
    assert call_operation("genomi.describe_context")["active_genome_index_access"]["approved"] is True


def test_an_approval_whose_save_was_interrupted_is_listed_once_the_save_is_completed(tmp_path, monkeypatch):
    from genomi.runtime.context import storage

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.setenv("GENOMI_SESSION_ID", "interrupted-chat")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    source = vcf("patient.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60")["path"]
    save = storage._save_context_at_path_locked
    interrupted = []

    def stop_once(*args, **kwargs):
        if not interrupted and (tmp_path / "home" / storage._AUTHORITY_TRANSACTION_FILE).exists():
            interrupted.append(True)
            raise OSError("the disk went away")
        return save(*args, **kwargs)

    monkeypatch.setattr(storage, "_save_context_at_path_locked", stop_once)
    with pytest.raises((OperationError, OSError)):
        call_operation("genomi.parse_source", {"source": source})
    assert interrupted

    # The next call completes that save: the approval is live, and it is listed with its own chat and basis.
    listed = call_operation("active_genome_index.list_privacy_activity")["privacy_activity"]
    approved = [event for event in listed if event["kind"] == "genome_access_approved"]
    assert [(event["basis"], event["in_this_chat"]) for event in approved] == [("genome_source_supplied", True)]
    assert call_operation("genomi.describe_context")["active_genome_index_access"]["approved"] is True
