"""Compare MCP tool discovery and lossless evidence views on synthetic records."""

import json
import os
from unittest.mock import patch

import tiktoken

from genomi.operations import operation_discovery_payload
from tests.test_compact_evidence import CompactEvidenceTests, _unpack


def sizes(obj):
    text = json.dumps(obj, separators=(",", ":"))
    return len(text.encode()), len(
        tiktoken.get_encoding("o200k_base").encode_ordinary(text)
    )


def measure():
    with patch.dict(os.environ, GENOMI_MCP_GENOMILAB="0"):
        core = operation_discovery_payload()
        lab = operation_discovery_payload(capability="genomilab")
    with patch.dict(os.environ, GENOMI_MCP_GENOMILAB="1"):
        opted = operation_discovery_payload()
    for name, payload in [("core", core), ("lab", lab), ("opt_in", opted)]:
        print(name, "tools", len(payload["tools"]), "bytes_tokens", sizes(payload))
    assert {t["name"] for t in opted["tools"]} == {
        t["name"] for t in core["tools"] + lab["tools"]
    }
    for name in ("clinvar.scan_candidates", "health_markers.review_genome"):
        fixture = CompactEvidenceTests()
        try:
            fixture.setUp()
            compact = fixture._compact(name)
            trace = compact["full_trace"]
            replay = fixture.tool(trace["operation"], **trace["params"])
            full = dict(replay["operation_result"], dispatched_tool=name)
            assert (
                _unpack({k: v for k, v in compact.items() if k != "full_trace"}) == full
            )
            print(
                name,
                "full",
                sizes(full),
                "compact",
                sizes(compact),
                "replay",
                sizes(replay),
            )
        finally:
            fixture.doCleanups()


if __name__ == "__main__":
    measure()
