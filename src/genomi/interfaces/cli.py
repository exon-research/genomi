from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .. import __version__
from .._python_api import PYTHON_HELP
from ..operations import (
    OperationError,
    call_operation,
    load_params,
    operation_discovery_payload,
)
from . import mcp
from .presentation import present_result

# `genomi serve` (the MCP launcher), `genomi install` (setup install/update),
# and `genomi --help` are available
# without GENOMI_CLI=1. The variable is
# intentionally undocumented in agent-facing material.
_AGENT_ONLY_SUBCOMMANDS = ("tools", "call", "workflow")
_CLI_GATE_ENV = "GENOMI_CLI"


def _cli_gate_active() -> bool:
    return os.environ.get(_CLI_GATE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _cli_gate_block_message(area: str) -> str:
    return f"genomi: `{area}` is not available from the shell. Use the MCP server."


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "area", None) in _AGENT_ONLY_SUBCOMMANDS and not _cli_gate_active():
        print(_cli_gate_block_message(args.area), file=sys.stderr)
        return 2
    try:
        payload = args.func(args)
    except OperationError as exc:
        print(json.dumps(exc.to_json(operation=getattr(args, "operation", None)), indent=2, sort_keys=True), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"genomi: error: {exc}", file=sys.stderr)
        return 1
    if payload is not None:
        print(json.dumps(payload, indent=2, sort_keys=False))
        if args.area == "install" and payload.get("status") == "partial":
            return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="genomi",
        epilog=PYTHON_HELP,
        description="Agent-facing genomics runtime for local genome analysis and evidence-grounded DNA research.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="area", required=True)

    tools_parser = subparsers.add_parser("tools", help="List Genomi operation tools for agents and MCP clients.")
    tools_parser.add_argument("--capability", help="Limit discovery to one capability, such as pharmacogenomics or gwas-catalog.")
    tools_parser.add_argument("--namespace", help="Debug/audit filter for one operation namespace, such as genomi or active_genome_index.")
    tools_parser.add_argument("--operation", help="Inspect one qualified tool and its focused skill.")
    tools_parser.set_defaults(func=_cmd_tools)

    call_parser = subparsers.add_parser("call", help="Call a Genomi operation by name with JSON parameters.")
    call_parser.add_argument("operation")
    call_parser.add_argument("--params", default=None, help="JSON object with operation parameters.")
    call_parser.add_argument("--params-file", type=Path, default=None, help="Path to a JSON object with operation parameters.")
    call_parser.add_argument(
        "--debug-raw",
        action="store_true",
        help="Dump the uncompacted result dict (developer use). Not exposed via MCP.",
    )
    call_parser.set_defaults(func=_cmd_call)

    serve_parser = subparsers.add_parser("serve", help="Serve Genomi tools over MCP stdio or HTTP.")
    serve_parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default=os.environ.get("GENOMI_MCP_TRANSPORT", "stdio"),
        help="MCP transport to serve. Defaults to stdio for existing host configs.",
    )
    serve_parser.add_argument(
        "--host",
        default=os.environ.get("GENOMI_HTTP_HOST", mcp.DEFAULT_HTTP_HOST),
        help="HTTP bind host when --transport=http.",
    )
    serve_parser.add_argument(
        "--port",
        type=int,
        help=f"HTTP bind port. Defaults to PORT, then GENOMI_HTTP_PORT, then {mcp.DEFAULT_HTTP_PORT}.",
    )
    serve_parser.set_defaults(func=_cmd_serve)

    install_parser = subparsers.add_parser(
        "install",
        help="Install or refresh runtime code (git pull when not a packaged distro), all reference libraries, and migrate approved genome indexes from retained evidence.",
    )
    install_parser.add_argument(
        "--libraries",
        default="everything",
        help=(
            "Which reference libraries to materialize. Defaults to 'everything' — "
            "`genomi install` updates all of them. Idempotent: "
            "only missing libraries download (pass --force to refresh). Name a "
            "purpose or exact library IDs (e.g. common-questions, clinvar-grch38) "
            "to install just that subset."
        ),
    )
    install_parser.add_argument(
        "--response-profile",
        choices=["eli5", "patient", "literate", "expert"],
        help="Persist the default response profile for downstream Genomi answers.",
    )
    install_parser.add_argument("--force", action="store_true", help="Refresh selected libraries even when cached.")
    install_parser.add_argument("--msigdb-gmt", help="Path to an official MSigDB Hallmark GMT export.")
    install_parser.add_argument("--msigdb-gmt-url", help="Download URL for an official MSigDB Hallmark GMT export.")
    install_parser.add_argument(
        "--alphagenome-avi-source", choices=("official", "huggingface"),
        help="Stream the official AVI ZIP or pinned third-party indexed VCF. Defaults to selecting AVI only.",
    )
    install_parser.add_argument(
        "--alphagenome-avi", help="Local GRCh38 AVI ZIP, TSV/BGZF or sites-only raw/phred VCF."
    )
    install_parser.add_argument(
        "--alphagenome-avi-url", help="Download URL for an official GRCh38 AlphaGenome AVI scores file."
    )
    install_parser.add_argument(
        "--alphagenome-avi-version", help="Optional release label recorded for the AlphaGenome AVI file."
    )
    install_parser.add_argument("--pharmcat-version", help="Pin a PharmCAT release tag.")
    install_parser.add_argument("--ancestry-panel-url", help="Override the ancestry panel tarball URL.")
    install_parser.add_argument("--ancestry-panel-dir", help="Copy a prebuilt compact ancestry panel directory.")
    install_parser.set_defaults(func=_cmd_install)

    workflow_parser = subparsers.add_parser("workflow", help="Print the agent runtime and evidence contracts.")
    workflow_parser.set_defaults(func=_cmd_workflow)

    return parser


def _cmd_tools(args: argparse.Namespace) -> dict[str, Any]:
    return operation_discovery_payload(capability=args.capability, namespace=args.namespace, operation=args.operation)


def _cmd_call(args: argparse.Namespace) -> dict[str, Any]:
    payload = call_operation(args.operation, load_params(args.params, args.params_file))
    if getattr(args, "debug_raw", False):
        return payload
    return present_result(args.operation, payload)


def _cmd_serve(args: argparse.Namespace) -> None:
    if args.transport == "http":
        port = args.port
        if port is None:
            port = int(os.environ.get("PORT", os.environ.get("GENOMI_HTTP_PORT", str(mcp.DEFAULT_HTTP_PORT))))
        raise SystemExit(mcp.serve_http(host=args.host, port=port))
    raise SystemExit(mcp.serve_stdio())


def _cmd_install(args: argparse.Namespace) -> dict[str, Any]:
    # The operation always updates everything it can (runtime + libraries +
    # reindex + AGI migration) — there are no skip flags to pass. The CLI just
    # forwards the library selection (default everything) and force.
    params: dict[str, Any] = {
        "libraries": args.libraries,
        "force": bool(args.force),
    }
    for attr in (
        "response_profile",
        "msigdb_gmt",
        "msigdb_gmt_url",
        "alphagenome_avi",
        "alphagenome_avi_url",
        "alphagenome_avi_source",
        "alphagenome_avi_version",
        "pharmcat_version",
        "ancestry_panel_url",
        "ancestry_panel_dir",
    ):
        value = getattr(args, attr, None)
        if value:
            params[attr] = value
    if args.libraries == "everything" and (args.alphagenome_avi or args.alphagenome_avi_url or args.alphagenome_avi_source):
        params["libraries"] = "alphagenome-avi-grch38"
    return call_operation("genomi.install", params)


def _cmd_workflow(args: argparse.Namespace) -> dict[str, Any]:
    from ..capabilities.clinvar import static_annotation
    from ..capabilities.research import intent_research
    from ..runtime.handoff import evidence_context

    return {
        "status": "ok",
        "runtime": {
            "name": "genomi",
            "primary_interfaces": ["MCP tools/list", "genomi.invoke", "genomi serve"],
            "skill_root": "SKILL.md",
            "skill_dispatch": "genomi.invoke",
        },
        "agent_usage": [
            "Read the relevant skill in skills/<capability>/SKILL.md (auto-loaded by Anthropic Claude Code Skills as genomi-<capability>) before calling capability tools.",
            "Call genomi.*, journal.* and research.* directly. Reach every other capability tool through genomi.invoke({tool, params}).",
            "Use genotype support, callability, source review, or coverage tools only when those evidence facts matter.",
        ],
        "workflow": [
            static_annotation.workflow_contract(),
            intent_research.workflow_contract(),
        ],
        "evidence_context": evidence_context(
            "static",
            reason="If the user provided a genome source or asks to inspect an Active Genome Index, start with source intake. Otherwise choose the target-specific tool directly.",
        ),
    }
