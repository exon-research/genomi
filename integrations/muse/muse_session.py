"""A single Muse task using the installed Genomi MCP server over private stdio."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys


class Session:
    def __init__(self, process: subprocess.Popen):
        self.process = process
        self.sequence = 0

    def _send(self, payload: dict) -> None:
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **payload}) + "\n")
        self.process.stdin.flush()

    def request(self, method: str, params: dict) -> dict:
        self.sequence += 1
        self._send({"method": method, "params": params, "id": self.sequence})
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("Genomi stdio disconnected")
        reply = json.loads(line)
        if reply.get("id") != self.sequence or "result" not in reply:
            raise RuntimeError(reply.get("error", "Unexpected MCP response"))
        return reply["result"]

    def initialize(self) -> None:
        self.request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "genomi-muse", "version": "0.1.0"},
        })
        self._send({"method": "notifications/initialized"})

    def call(self, name: str, **arguments) -> dict:
        """Follow the server's polling contract without resubmitting an operation."""
        while True:
            result = self.request("tools/call", {"name": name, "arguments": arguments})
            payload = json.loads(result["content"][0]["text"])
            if result.get("isError") or payload.get("status") == "failed":
                raise RuntimeError(payload)
            if payload.get("status") != "in_progress" or "check" not in payload:
                return payload.get("operation_result", payload) if name == "genomi.check_background_job" else payload
            name = "genomi.check_background_job"
            arguments = payload["check"]["params"]


@contextmanager
def session(command: Path | None = None):
    """A fresh server for each context. Never reuse a VM-wide chat grant."""
    if command is None and Path(__file__).absolute().with_name("muse_update.py").is_symlink():
        from muse_update import update

        notice = update(if_due=True)
        if notice["status"] in {"update_available", "setup_incomplete"}:
            print(json.dumps({"genomi_muse_update": notice}), file=sys.stderr)
    command = (command or Path(__file__).absolute().with_name("genomi")).resolve(strict=True)
    env = dict(os.environ)
    for key in ("GENOMI_CONTEXT", "GENOMI_SESSION_ID", "CODEX_THREAD_ID",
                "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "GENOMI_SHARED_EVIDENCE_DB"):
        env.pop(key, None)
    env["GENOMI_CONTEXT_POLICY"] = "explicit"
    env["GENOMI_HOME"] = str(command.parent.parent)
    with subprocess.Popen(
        [str(command), "serve", "--transport", "stdio"], env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
    ) as server:
        try:
            client = Session(server)
            client.initialize()
            yield client
        finally:
            server.stdin.close()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
