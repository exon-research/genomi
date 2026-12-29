from __future__ import annotations

import hashlib
import json
import os
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, TextIO
from urllib.parse import urlparse

from .._python_api import PYTHON_HELP
from ..operations import (
    OperationError,
    call_operation,
    defaults_applied_for_call,
    operation_discovery_payload,
    require_params_in_input_schema,
)
from ..runtime import background_jobs, context, file_digests
from .presentation import present_error, present_result
from .evidence_view import job_evidence_view
from .person_confirmation import StdioPeer, confirm_with_person, settle_confirmation

JsonObject = dict[str, Any]
JSONRPC_VERSION = "2.0"
MCP_PROTOCOL_VERSION = "2024-11-05"
# The version in which a server may put a question to the host's user.
MCP_PROTOCOL_VERSION_WITH_PROMPTS = "2025-06-18"
BACKGROUND_DIRECT_OPERATIONS = {"genomi.check_background_job"}
DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 8765
MAX_HTTP_REQUEST_BYTES = 64 * 1024 * 1024


def serve_stdio(stdin: TextIO | None = None, stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    from .stdio_idle import requests

    output_stream = stdout or sys.stdout
    error_stream = stderr or sys.stderr
    peer = StdioPeer(stdin if stdin is not None else requests(sys.stdin), output_stream)
    print("[genomi] starting MCP server on stdio", file=error_stream, flush=True)
    for line in peer:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except (json.JSONDecodeError, RecursionError) as exc:
            _write(output_stream, _error(None, -32700, f"Parse error: {exc}"))
            continue
        if not isinstance(request, dict):
            _write(output_stream, _error(None, -32600, "Invalid Request: a request is one JSON object."))
            continue
        response = handle_request(request, transport="stdio", peer=peer)
        if response is not None:
            _write(output_stream, response)
    return 0


def serve_http(
    *,
    host: str = DEFAULT_HTTP_HOST,
    port: int = DEFAULT_HTTP_PORT,
    stderr: TextIO | None = None,
) -> int:
    error_stream = stderr or sys.stderr
    server = make_http_server(host, port)
    print(f"[genomi] starting MCP server on http://{host}:{port}/mcp", file=error_stream, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


def make_http_server(host: str = DEFAULT_HTTP_HOST, port: int = DEFAULT_HTTP_PORT) -> ThreadingHTTPServer:
    return _GenomiMCPHTTPServer((host, port), _GenomiMCPHTTPRequestHandler)


def handle_request(
    request: JsonObject, *, transport: str = "in_process", peer: StdioPeer | None = None
) -> JsonObject | None:
    request_id = request.get("id")
    method = request.get("method")
    params = request.get("params", {})
    if not isinstance(params, dict):
        return _error(request_id, -32602, "params must be an object")

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        if transport == "stdio":
            from ..runtime.context.anonymous import begin_anonymous_session

            begin_anonymous_session()
            file_digests.reset_host()
            _FAILED_CALL_COUNTS.clear()
        requested = params.get("protocolVersion")
        # Only the stdio server can put a question to the host's user.
        with_prompts = peer is not None and isinstance(requested, str) and requested >= MCP_PROTOCOL_VERSION_WITH_PROMPTS
        if peer is not None:
            offered = params.get("capabilities")
            peer.asks_person = with_prompts and isinstance(offered, dict) and isinstance(offered.get("elicitation"), dict)
        return _result(
            request_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION_WITH_PROMPTS if with_prompts else MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "genomi", "version": "0.1.0"},
                "instructions": PYTHON_HELP,
            },
        )
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        try:
            if "operations" in params and (
                params["operations"] is None or params.keys() - {"operations", "_meta", "cursor"}
            ):
                raise OperationError("invalid_params", "Supply operations as the only selector.")
            for key in ("operation", "namespace", "capability"):
                if key in params and (not isinstance(params[key], str) or not params[key].strip()):
                    raise OperationError("invalid_params", f"{key} must be a nonempty string.")
            return _result(request_id, operation_discovery_payload(
                capability=params.get("capability"),
                namespace=params.get("namespace"),
                operation=params.get("operation"),
                operations=params.get("operations"),
            ))
        except OperationError as exc:
            return _error(request_id, -32602, exc.message, data=exc.details)
    if method == "tools/call":
        if not isinstance(params, dict):
            return _error(request_id, -32602, "tools/call params must be an object")
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str):
            return _error(request_id, -32602, "tools/call requires a string name")
        if not isinstance(arguments, dict):
            return _error(request_id, -32602, "tools/call arguments must be an object")
        try:
            accepted = confirm_with_person(peer, name, arguments)
            with file_digests.host_scope():
                presented = _call_tool(name, dict(arguments))
            settle_confirmation(peer, accepted, presented)
        except OperationError as exc:
            return _tool_error(request_id, name, arguments, exc)
        except Exception as exc:
            return _tool_error(request_id, name, arguments, OperationError("internal_error", str(exc)))
        _FAILED_CALL_COUNTS.pop(_call_key(name, arguments), None)
        return _result(
            request_id,
            {"content": [{"type": "text", "text": _result_text(presented)}]},
        )
    return _error(request_id, -32601, f"Method not found: {method}")


def _call_tool(name: str, arguments: JsonObject) -> JsonObject:
    if name != "genomi.invoke":
        require_params_in_input_schema(name, arguments)
    # Tool metadata is local and bounded, just like tools/list. The complete
    # resource inventory can inspect installed data and still runs in a worker.
    discovery = name == "genomi.list_resources" and "tools" in arguments
    if _background_enabled() and not discovery and name not in BACKGROUND_DIRECT_OPERATIONS:
        # Validate in the long-lived host. Queue the actual operation, so a
        # fresh worker need not load the dispatcher and validate a second time.
        operation, params = name, arguments
        if name == "genomi.invoke":
            from ..operations.registry.validation import validate_invocation

            target, params = validate_invocation(arguments)
            operation = target.name
        timeout_seconds = background_jobs.background_timeout_seconds()
        request = background_jobs.start_operation_job(operation, params)
        job = background_jobs.wait_for_job(str(request["job_id"]), timeout_seconds=timeout_seconds)
        if job.get("status") == "completed":
            result = job.get("result") or {}
            if not isinstance(result, dict):
                raise OperationError("invalid_background_result", "background operation result must be an object")
            presented = job_evidence_view(
                job, present_result(operation, result),
                compact=name == "genomi.invoke" and arguments.get("view") == "compact",
            )
        elif job.get("status") == "failed":
            error = job.get("error") if isinstance(job.get("error"), dict) else {}
            failure = OperationError.from_job_error(
                error,
                default_code="background_job_failed",
                default_message="Background job failed.",
            )
            if name == "genomi.invoke":
                failure.details.update(dispatched_tool=operation, skill=target.skill)
            raise failure
        else:
            presented = background_jobs.public_job_status(
                {**job, "reused_existing": bool(request.get("reused_existing"))}, timeout_seconds=timeout_seconds,
            )
            if name == "genomi.invoke" and arguments.get("view") == "compact":
                presented["check"]["params"]["view"] = "compact"
            defaults = defaults_applied_for_call(operation, params)
            if defaults:
                presented["defaults_applied"] = defaults
        if name == "genomi.invoke":
            presented["dispatched_tool"] = operation
        return presented

    result = call_operation(name, arguments)
    return present_result(name, result)


# How many times each exact call (name and arguments) has failed since it last
# succeeded. A repeat cannot succeed until an argument or a prerequisite
# changes, so the error says so instead of looking like a fresh failure.
_FAILED_CALL_COUNTS: dict[bytes, tuple[str, int]] = {}
_FAILED_CALL_COUNTS_LIMIT = 256
REPEATED_FAILED_CALL_GUIDANCE = "repeated_identical_failed_call:change_arguments_or_ask_user"


def _result_text(presented: dict[str, Any]) -> str:
    # The reader is a host agent: the result is one compact JSON object, with no
    # indentation spent on its context window.
    return json.dumps(presented, separators=(",", ":"))


def _call_key(name: str, arguments: JsonObject) -> bytes:
    # Never retain raw paths or patient-supplied arguments between calls.
    scope = context.context_scope()
    key = [scope["type"], scope["id"], name, arguments]
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).digest()


def _tool_error(request_id: Any, name: str, arguments: JsonObject, exc: OperationError) -> JsonObject:
    payload = exc.to_json(operation=name)
    call_key = _call_key(name, arguments)
    previous_code, prior = _FAILED_CALL_COUNTS.pop(call_key, ("", 0))
    streak = prior + 1 if previous_code == exc.code else 1
    if len(_FAILED_CALL_COUNTS) >= _FAILED_CALL_COUNTS_LIMIT:
        _FAILED_CALL_COUNTS.pop(next(iter(_FAILED_CALL_COUNTS)))
    _FAILED_CALL_COUNTS[call_key] = (exc.code, streak)
    if streak > 1:
        payload["identical_failed_call_count"] = streak
        envelope = payload.get("evidence_envelope")
        if isinstance(envelope, dict):
            envelope["guidance"] = [REPEATED_FAILED_CALL_GUIDANCE, *envelope.get("guidance", [])]
    return _result(
        request_id,
        {
            "content": [{"type": "text", "text": _result_text(present_error(payload))}],
            "isError": True,
        },
    )


def handle_http_payload(payload: Any) -> tuple[int, JsonObject | list[JsonObject] | None]:
    """Handle a JSON-RPC HTTP payload using the same implementation as stdio MCP."""

    if isinstance(payload, list):
        responses: list[JsonObject] = []
        for item in payload:
            response = handle_request(item, transport="http") if isinstance(item, dict) else _error(None, -32600, "Invalid Request")
            if response is not None:
                responses.append(response)
        return (HTTPStatus.OK, responses) if responses else (HTTPStatus.ACCEPTED, None)
    if isinstance(payload, dict):
        response = handle_request(payload, transport="http")
        return (HTTPStatus.OK, response) if response is not None else (HTTPStatus.ACCEPTED, None)
    return HTTPStatus.BAD_REQUEST, _error(None, -32600, "Invalid Request")


class _GenomiMCPHTTPServer(ThreadingHTTPServer):
    daemon_threads = True


class _GenomiMCPHTTPRequestHandler(BaseHTTPRequestHandler):
    server_version = "GenomiMCP/0.1"

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in {"/", "/health"}:
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "server": "genomi",
                    "transport": "http",
                    "mcp_endpoint": "/mcp",
                },
            )
            return
        self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_common_headers("0")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept, Mcp-Session-Id")
        self.end_headers()

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path not in {"/mcp", "/mcp/"}:
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return

        content_length = self.headers.get("Content-Length")
        if content_length is None:
            self._send_json(HTTPStatus.LENGTH_REQUIRED, _error(None, -32600, "Missing Content-Length"))
            return
        try:
            length = int(content_length)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, _error(None, -32600, "Invalid Content-Length"))
            return
        if length < 0 or length > MAX_HTTP_REQUEST_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, _error(None, -32600, "Request body too large"))
            return

        body = self.rfile.read(length)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, _error(None, -32700, f"Parse error: {exc}"))
            return

        status, response = handle_http_payload(payload)
        self._send_json(status, response)

    def log_message(self, format: str, *args: Any) -> None:
        print(f"[genomi] http {self.address_string()} - {format % args}", file=sys.stderr, flush=True)

    def _send_json(self, status: int, payload: JsonObject | list[JsonObject] | None) -> None:
        body = b"" if payload is None else (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self.send_response(status)
        self._send_common_headers(str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_common_headers(self, content_length: str) -> None:
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", content_length)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")


def _background_enabled() -> bool:
    env_value = os.environ.get("GENOMI_MCP_BACKGROUND", "1").strip().lower()
    return env_value not in {"0", "false", "no", "off", "disabled"}


def _result(request_id: Any, result: JsonObject) -> JsonObject:
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str, *, data: JsonObject | None = None) -> JsonObject:
    error: JsonObject = {"code": code, "message": message}
    if data:
        error["data"] = data
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "error": error}


def _write(stream: TextIO, payload: JsonObject) -> None:
    stream.write(json.dumps(payload, separators=(",", ":")) + "\n")
    stream.flush()
