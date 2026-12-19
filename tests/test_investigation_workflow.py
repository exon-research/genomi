"""A multi-chat investigation driven by a host agent through MCP, on a synthetic genome.

The host plans, splits work between reviewers and writes the answer. Genomi
supplies evidence and keeps the record that lets a later chat continue.
"""

from __future__ import annotations

import json

import pytest

from genomi.interfaces.mcp import handle_request
from tests.test_multi_intake import vcf

TOPIC = {"type": "condition", "label": "synthetic neuromuscular condition"}


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    monkeypatch.delenv("GENOMI_SHARED_EVIDENCE_DB", raising=False)

    def start(name):
        monkeypatch.setenv("GENOMI_SESSION_ID", name)

    start("first-chat")
    return start


def call(name, *, rejected=False, **arguments):
    response = handle_request({
        "jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": {"name": name, "arguments": arguments},
    })["result"]
    payload = json.loads(response["content"][0]["text"])
    assert response.get("isError", False) is rejected, payload
    return payload


def invoke(tool, **params):
    return call("genomi.invoke", tool=tool, params=params)


def write(entry_type, content, **fields):
    return call("journal.append_entry", scope="genome", entry_type=entry_type, content=content, target=TOPIC, **fields)


def test_an_investigation_is_planned_split_recorded_resumed_and_revised(chat):
    listed = {tool["name"] for tool in handle_request({"jsonrpc": "2.0", "method": "tools/list", "id": 1})["result"]["tools"]}
    assert {"journal.append_entry", "journal.summarize", "research.list_sources", "genomi.invoke"} <= listed

    parsed = call("genomi.parse_source", source=vcf("patient.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60")["path"],
                  user_nickname="Synthetic patient")
    agi_id = parsed["active_genome_index"]["agi_id"]

    # What the person says about themselves is kept with their genome.
    report = write("patient_report", "Muscle weakness since childhood; creatine kinase 900 U/L last year.")["entry"]
    assert report["genome_snapshot"]["is_current"] is True

    # The host forms its reviewers and records the plan. Genomi runs none of them.
    plan = write(
        "plan",
        "Reviewers: genotype_reviewer checks the call; protein_reviewer checks the protein change; "
        "literature_reviewer lists sources to read.",
    )["entry"]

    # Each reviewer calls evidence tools and writes its finding once, under its own name.
    looked_up = invoke("variant.resolve", rsid="rs42")
    assert looked_up["dispatched_tool"] == "variant.resolve"
    genotype = write(
        "observation",
        "The genome carries one copy of the rs42 alternate allele with passing depth and quality.",
        created_by="genotype_reviewer",
        deduplication_key="round-1/genotype_reviewer",
        evidence_links=[{"operation": "variant.resolve", "params": {"rsid": "rs42"}, "privacy_scope": "personal"}],
    )["entry"]
    retried = write(
        "observation",
        "The genome carries one copy of the rs42 alternate allele with passing depth and quality.",
        created_by="genotype_reviewer",
        deduplication_key="round-1/genotype_reviewer",
        evidence_links=[{"operation": "variant.resolve", "params": {"rsid": "rs42"}, "privacy_scope": "personal"}],
    )
    assert retried["already_recorded"] is True and retried["entry"]["entry_id"] == genotype["entry_id"]

    change = {"protein_sequence": "MKRHLLW", "substitution": "p.Arg3His",
              "coding_sequence": "ATGAAACGTCATCTGCTGTGGTAA", "coding_change": "c.8G>A"}
    checked = invoke("sequence.verify_protein_substitution", **change)
    assert checked["verified"] is True
    protein = write(
        "observation",
        "p.Arg3His matches the reference residue and the coding change encodes it.",
        created_by="protein_reviewer",
        deduplication_key="round-1/protein_reviewer",
        evidence_links=[{"operation": "sequence.verify_protein_substitution", "params": change}],
    )["entry"]
    # Genomi matched each link to the call it completed in this chat and wrote the call's digests itself.
    for entry in (genotype, protein):
        link, = entry["evidence_links"]
        assert "host_supplied" not in link and len(link["input_digest"]) == len(link["output_digest"]) == 64
    # A call Genomi did not complete in this chat cannot be linked as one it did.
    assert write("observation", "rs7 was looked up.", rejected=True,
                 evidence_links=[{"operation": "variant.resolve", "params": {"rsid": "rs7"}}])["error"] == (
        "evidence_link_call_not_completed_in_this_session"
    )

    sources = call("research.list_sources", target_type="condition")
    assert {"clinicaltrials_gov", "uniprot"} & {source["source_id"] for source in sources["sources"]}
    write("protocol_note", "Read the trial registry and UniProt entries next.", created_by="literature_reviewer",
          deduplication_key="round-1/literature_reviewer")

    hypothesis = write(
        "hypothesis",
        "The rs42 genotype may contribute to the weakness; one copy alone is not established as sufficient.",
        cited_entry_ids=[genotype["entry_id"], protein["entry_id"]],
    )["entry"]
    brief = write(
        "summary",
        "One supported genotype and a verified protein change; contribution to the condition is a hypothesis.",
        cited_entry_ids=[report["entry_id"], hypothesis["entry_id"]],
    )["entry"]
    # A summary rests on the evidence behind everything it cites, at any depth.
    assert hypothesis["cited_evidence_operations"] == ["sequence.verify_protein_substitution", "variant.resolve"]
    assert brief["cited_evidence_operations"] == ["sequence.verify_protein_substitution", "variant.resolve"]

    # A later chat sees nothing of this genome until the person approves it again.
    chat("later-chat")
    assert call("journal.summarize")["entry_count"] == 0
    assert call("journal.summarize", scope="genome", rejected=True)["error"] == "active_genome_index_approval_required"
    call("active_genome_index.approve_access", approved_by_user=True, agi_id=agi_id)

    overview = call("journal.summarize")
    assert [listed["target"] for listed in overview["targets"]] == [TOPIC]
    resumed = call("journal.summarize", target=TOPIC)
    state = resumed["summary"]
    assert [entry["entry_id"] for entry in state["patient_reports"]] == [report["entry_id"]]
    assert [entry["entry_id"] for entry in state["plans"]] == [plan["entry_id"]]
    assert [entry["entry_id"] for entry in state["hypotheses"]] == [hypothesis["entry_id"]]
    assert [entry["entry_id"] for entry in state["summaries"]] == [brief["entry_id"]]
    assert state["entries_to_review"] == []
    assert {item["created_by"]: item["entry_count"] for item in state["contributors"]} == {
        "genotype_reviewer": 1, "host_agent": 4, "literature_reviewer": 1, "protein_reviewer": 1,
    }
    by_reviewer = call("journal.search_entries", scope="genome", created_by="protein_reviewer")["entries"]
    assert [entry["entry_id"] for entry in by_reviewer] == [protein["entry_id"]]

    # New information from the person leads to a new version of the hypothesis and of the brief.
    update = write("patient_report", "Exercise intolerance was newly documented this month.")["entry"]
    revised_hypothesis = write(
        "hypothesis",
        "The rs42 genotype may contribute to weakness and exercise intolerance; still not established as sufficient.",
        cited_entry_ids=[genotype["entry_id"], protein["entry_id"], update["entry_id"]],
        supersedes_entry_id=hypothesis["entry_id"],
    )
    assert revised_hypothesis["entry"]["version"] == 2
    assert revised_hypothesis["changes_from_superseded"]["cited_entry_ids_added"] == [update["entry_id"]]

    stale = call("journal.summarize", target=TOPIC)["summary"]["entries_to_review"]
    assert [(entry["entry_id"], entry["review_reasons"]) for entry in stale] == [
        (brief["entry_id"], ["cited_entry_superseded"])
    ]
    revised_brief = write(
        "summary",
        "The genotype remains a hypothesis; the new symptom is consistent with it.",
        cited_entry_ids=[report["entry_id"], update["entry_id"], revised_hypothesis["entry"]["entry_id"]],
        supersedes_entry_id=brief["entry_id"],
    )
    assert revised_brief["entry"]["version"] == 2
    assert revised_brief["changes_from_superseded"] == {
        "cited_entry_ids_added": sorted([update["entry_id"], revised_hypothesis["entry"]["entry_id"]]),
        "cited_entry_ids_removed": [hypothesis["entry_id"]],
        "evidence_operations_added": [],
        "evidence_operations_removed": [],
        "genome_snapshot_changed": False,
    }

    current = call("journal.summarize", target=TOPIC)
    assert current["superseded_entry_count"] == 2
    assert [entry["entry_id"] for entry in current["summary"]["hypotheses"]] == [revised_hypothesis["entry"]["entry_id"]]
    assert [entry["entry_id"] for entry in current["summary"]["summaries"]] == [revised_brief["entry"]["entry_id"]]
    assert current["summary"]["entries_to_review"] == []

    # A correction to evidence reaches everything that rests on it.
    call("journal.append_entry", entry_id=genotype["entry_id"], amendment_type="correction",
         content="Depth is below the review threshold on re-inspection.")
    flagged = {entry["entry_id"]: entry["review_reasons"]
               for entry in call("journal.summarize", target=TOPIC)["summary"]["entries_to_review"]}
    assert flagged == {
        genotype["entry_id"]: ["corrected"],
        revised_hypothesis["entry"]["entry_id"]: ["cited_entry_corrected"],
        revised_brief["entry"]["entry_id"]: ["cited_entry_corrected"],
    }

    # Revoking access closes the genome's journal for this chat.
    call("active_genome_index.revoke_access", agi_id=agi_id)
    assert call("journal.summarize", scope="genome", rejected=True)["error"] == "active_genome_index_approval_required"
    assert call("journal.summarize")["entry_count"] == 0
