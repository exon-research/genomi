"""Compare MCP tool discovery and lossless evidence views on synthetic records."""

import json

import tiktoken

from genomi.operations import operation_discovery_payload
from tests.test_compact_evidence import CompactEvidenceTests, _unpack


def sizes(obj):
    text = json.dumps(obj, separators=(",", ":"))
    return len(text.encode()), len(
        tiktoken.get_encoding("o200k_base").encode_ordinary(text)
    )


def measure():
    core = operation_discovery_payload()
    print("core", "tools", len(core["tools"]), "bytes_tokens", sizes(core))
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
