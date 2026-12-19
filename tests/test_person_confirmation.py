"""Where the host can prompt its user, the person answers an approval, not the agent."""

from __future__ import annotations

import io
import json

import pytest

from genomi.interfaces import mcp
from genomi.operations import call_operation
from tests.test_multi_intake import vcf


@pytest.fixture
def genome(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.setenv("GENOMI_SESSION_ID", "prompted-chat")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    source = vcf("patient.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60")["path"]
    agi_id = call_operation("genomi.parse_source", {"source": source})["active_genome_index"]["agi_id"]
    call_operation("active_genome_index.revoke_access", {"agi_id": agi_id})
    return agi_id


def _initialize(*, prompts: bool, version: str = "2025-06-18") -> dict:
    capabilities = {"elicitation": {}} if prompts else {}
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": capabilities, "clientInfo": {"name": "host"}}}


def _approve(agi_id: str, request_id: int = 2, **limits) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {
        "name": "genomi.invoke",
        "arguments": {"tool": "active_genome_index.approve_access", "params": {"approved_by_user": True, "agi_id": agi_id, **limits}},
    }}


def _answer(action: str, asked: int = 1) -> dict:
    return {"jsonrpc": "2.0", "id": f"genomi-ask-{asked}", "result": {"action": action}}


def _serve(*messages: dict) -> list[dict]:
    out = io.StringIO()
    mcp.serve_stdio(io.StringIO("".join(json.dumps(message) + "\n" for message in messages)), out, io.StringIO())
    return [json.loads(line) for line in out.getvalue().splitlines()]


def _tool_result(written: list[dict], request_id: int) -> dict:
    (reply,) = [message for message in written if message.get("id") == request_id]
    return json.loads(reply["result"]["content"][0]["text"])


def _approved() -> bool:
    return bool(call_operation("genomi.describe_context")["active_genome_index_access"].get("approved"))


def test_the_person_is_asked_and_their_acceptance_is_recorded(genome):
    written = _serve(
        _initialize(prompts=True),
        _approve(genome, read_targets={"genes": ["BRCA2"], "rsids": ["rs42"]}, confirm_public_lookups=True),
        _answer("accept"),
    )
    assert written[0]["result"]["protocolVersion"] == "2025-06-18"
    (asked,) = [message for message in written if message.get("method") == "elicitation/create"]
    assert asked["id"] == "genomi-ask-1"
    assert "patient.vcf" in asked["params"]["message"] and genome[-12:] in asked["params"]["message"]
    assert "read part of the genome" in asked["params"]["message"]
    assert "genes BRCA2; variants rs42" in asked["params"]["message"]
    assert asked["params"]["requestedSchema"] == {"type": "object", "properties": {}}
    assert written.index(asked) < written.index(next(message for message in written if message.get("id") == 2))
    assert _tool_result(written, 2)["status"] == "completed"
    assert _approved()
    kinds = [event["kind"] for event in call_operation("active_genome_index.list_privacy_activity")["privacy_activity"]]
    assert kinds[:2] == ["approval_confirmed_by_person", "genome_access_approved"]  # newest first


@pytest.mark.parametrize(("answer", "code"), [
    ("decline", "approval_declined_by_person"),
    ("cancel", "approval_not_answered_by_person"),
])
def test_without_the_persons_acceptance_no_approval_is_recorded(genome, answer, code):
    written = _serve(_initialize(prompts=True), _approve(genome), _answer(answer))
    assert _tool_result(written, 2)["error"] == code
    assert not _approved()


def test_a_host_that_closes_before_answering_leaves_the_genome_closed(genome):
    written = _serve(_initialize(prompts=True), _approve(genome))
    assert _tool_result(written, 2)["error"] == "approval_not_answered_by_person"
    assert not _approved()


def test_a_request_sent_while_the_person_decides_is_served_after_their_answer(genome):
    ping = {"jsonrpc": "2.0", "id": 3, "method": "ping"}
    written = _serve(_initialize(prompts=True), _approve(genome), ping, _answer("accept"))
    answered = [message.get("id") for message in written if "result" in message]
    assert answered == [1, 2, 3]
    assert _approved()


def test_a_host_with_no_prompt_keeps_the_agents_statement(genome):
    written = _serve(_initialize(prompts=False), _approve(genome))
    assert [message for message in written if message.get("method")] == []
    assert _tool_result(written, 2)["status"] == "completed"
    assert _approved()


def test_a_host_on_the_earlier_protocol_is_not_sent_a_prompt(genome):
    written = _serve(_initialize(prompts=True, version="2024-11-05"), _approve(genome))
    assert written[0]["result"]["protocolVersion"] == "2024-11-05"
    assert [message for message in written if message.get("method")] == []
    assert _approved()


def test_a_host_that_has_no_such_prompt_after_all_is_treated_as_having_none(genome):
    rejected = {"jsonrpc": "2.0", "id": "genomi-ask-1", "error": {"code": -32601, "message": "Method not found"}}
    written = _serve(_initialize(prompts=True), _approve(genome), rejected, _approve(genome, request_id=4))
    assert len([message for message in written if message.get("method") == "elicitation/create"]) == 1
    assert _tool_result(written, 4)["status"] == "completed"


@pytest.mark.parametrize("reply", [
    {"error": {"code": -32001, "message": "Request timed out"}},
    {"error": {"code": -32603, "message": "Internal error"}},
    {"result": {"action": "approve"}},
    {"result": {}},
])
def test_a_prompt_that_fails_or_answers_something_else_approves_nothing(genome, reply):
    failed = {"jsonrpc": "2.0", "id": "genomi-ask-1", **reply}
    written = _serve(_initialize(prompts=True), _approve(genome), failed, _approve(genome, request_id=4), _answer("accept", 2))
    assert _tool_result(written, 2)["error"] == "approval_not_answered_by_person"
    # The host is still asked the next time.
    assert len([message for message in written if message.get("method") == "elicitation/create"]) == 2
    assert _tool_result(written, 4)["status"] == "completed"


def test_an_approval_that_ends_a_limit_the_person_set_says_so(genome):
    call_operation("active_genome_index.approve_access", {
        "approved_by_user": True, "agi_id": genome, "read_targets": {"genes": ["BRCA2"]}, "confirm_public_lookups": True,
    })
    written = _serve(_initialize(prompts=True), _approve(genome), _answer("decline"))
    (asked,) = [message for message in written if message.get("method") == "elicitation/create"]
    message = asked["params"]["message"]
    assert "read the whole genome" in message
    assert "This ends: reading only the genes and variants you named; asking you before each public lookup." in message
    assert call_operation("genomi.describe_context")["active_genome_index_access"]["read_targets"]["genes"] == ["BRCA2"]


def _parse(source: str, request_id: int = 2) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": "genomi.parse_source", "arguments": {"source": source}}}


def test_a_genome_file_is_opened_only_after_the_person_accepts(genome, tmp_path):
    source = str(tmp_path / "patient.vcf")
    written = _serve(_initialize(prompts=True), _parse(source), _answer("decline"))
    (asked,) = [message for message in written if message.get("method") == "elicitation/create"]
    assert "read the genome file patient.vcf in " in asked["params"]["message"]
    assert asked["params"]["message"].endswith(str(tmp_path)[-40:] + "?")
    assert _tool_result(written, 2)["error"] == "approval_declined_by_person"
    assert not _approved()

    written = _serve(_initialize(prompts=True), _parse(source), _answer("accept"), _parse(source, 3))
    assert _tool_result(written, 2)["status"] == "completed"
    assert _approved()
    # The chat reads this genome now, so parsing the same file again asks nothing.
    assert len([message for message in written if message.get("method") == "elicitation/create"]) == 1
    assert _tool_result(written, 3)["status"] == "completed"


def test_after_access_is_withdrawn_the_same_file_is_put_to_the_person_again(genome, tmp_path):
    source = str(tmp_path / "patient.vcf")
    revoke = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
        "name": "genomi.invoke", "arguments": {"tool": "active_genome_index.revoke_access", "params": {"agi_id": genome}},
    }}
    written = _serve(
        _initialize(prompts=True), _parse(source), _answer("accept"), revoke, _parse(source, 4), _answer("decline", 2),
    )
    assert len([message for message in written if message.get("method") == "elicitation/create"]) == 2
    assert _tool_result(written, 4)["error"] == "approval_declined_by_person"
    assert not _approved()


def test_an_acceptance_is_listed_only_when_the_call_it_allowed_went_through(genome):
    unknown = _approve("vcf-sha256-" + "0" * 64, read_targets={"genes": ["BRCA2"]})
    unknown["params"]["arguments"]["params"]["read_targets"] = {"genes": ["BRCA2"] * 11}
    known_but_refused = _approve(genome, read_targets={"genes": ["G%d" % n for n in range(11)]})
    written = _serve(_initialize(prompts=True), known_but_refused, _answer("accept"))
    assert "error" in _tool_result(written, 2)
    kinds = [event["kind"] for event in call_operation("active_genome_index.list_privacy_activity")["privacy_activity"]]
    assert "approval_confirmed_by_person" not in kinds


def test_a_line_that_is_not_a_request_is_answered_and_the_server_goes_on(genome):
    out = io.StringIO()
    lines = "[]\n5\nnull\n" + json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}) + "\n"
    mcp.serve_stdio(io.StringIO(lines), out, io.StringIO())
    written = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [message.get("error", {}).get("code") for message in written[:3]] == [-32600, -32600, -32600]
    assert written[3] == {"jsonrpc": "2.0", "id": 9, "result": {}}


def test_the_http_server_does_not_claim_it_can_prompt():
    reply = mcp.handle_request(_initialize(prompts=True), transport="http")
    assert reply["result"]["protocolVersion"] == "2024-11-05"


def test_an_unapproved_call_is_refused_without_troubling_the_person(genome):
    call = _approve(genome)
    call["params"]["arguments"]["params"]["approved_by_user"] = False
    written = _serve(_initialize(prompts=True), call)
    assert [message for message in written if message.get("method")] == []
    assert _tool_result(written, 2)["error"] == "approval_required"


def test_a_held_public_lookup_is_put_to_the_person_with_its_operation_and_sources(genome):
    call_operation("active_genome_index.approve_access", {"approved_by_user": True, "agi_id": genome, "confirm_public_lookups": True})
    held = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "research.fetch_source_records", "arguments": {"source": "pubmed", "query": "HFE"},
    }})
    waiting = json.loads(held["result"]["content"][0]["text"])
    assert waiting["error"] == "public_lookup_approval_required"
    digest = waiting["public_lookup"]["request_sha256"]

    written = _serve(_initialize(prompts=True), _approve(genome, public_lookup_request_sha256=digest), _answer("decline"))
    (asked,) = [message for message in written if message.get("method") == "elicitation/create"]
    assert "research.fetch_source_records" in asked["params"]["message"]
    assert "to pubmed_api while" in asked["params"]["message"]
    assert '"query": "HFE"' in asked["params"]["message"]
    assert _tool_result(written, 2)["error"] == "approval_declined_by_person"

    written = _serve(_initialize(prompts=True), _approve(genome, public_lookup_request_sha256=digest), _answer("accept"))
    assert _tool_result(written, 2)["approved_public_lookup"]["operation"] == "research.fetch_source_records"


def test_the_prompt_names_the_genome_genomi_resolved_not_what_the_call_says(genome):
    call = _approve(genome, nickname="Grandma's harmless test file", reason="routine")
    written = _serve(_initialize(prompts=True), call, _answer("decline"))
    (asked,) = [message for message in written if message.get("method") == "elicitation/create"]
    assert "patient.vcf" in asked["params"]["message"]
    assert "Grandma" not in asked["params"]["message"] and "routine" not in asked["params"]["message"]


def test_a_genome_genomi_does_not_know_is_refused_without_a_prompt(genome):
    written = _serve(_initialize(prompts=True), _approve("vcf-sha256-" + "0" * 64))
    assert [message for message in written if message.get("method")] == []
    assert _tool_result(written, 2)["error"] == "missing_context"
