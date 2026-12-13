"""Measure compact MCP JSON. Optional o200k_base counts require tiktoken."""

import json
import resource
import statistics
import sys
import time

start = time.perf_counter()
from genomi.operations import OPERATIONS, operation_discovery_payload  # noqa: E402

print(
    "registry_ms",
    round(1000 * (time.perf_counter() - start), 2),
    "peak_kib",
    resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    "modules",
    len(sys.modules),
)
if "--startup" in sys.argv:
    sys.exit()

import tiktoken  # noqa: E402

encoder = tiktoken.get_encoding("o200k_base")


def sizes(obj):
    text = json.dumps(obj, separators=(",", ":"))
    return len(text.encode()), len(encoder.encode_ordinary(text))


base = operation_discovery_payload()
print("tools/list", len(base["tools"]), sizes(base))
print("lab", sizes([t for t in base["tools"] if t["name"].startswith("genomilab.")]))
exact = {}
for op in OPERATIONS:
    payload = operation_discovery_payload(operation=op.name)
    assert payload["tools"] == [op.tool_definition()]
    exact[op.name] = sizes(payload)
print("exact", len(exact), "median", list(map(statistics.median, zip(*exact.values()))))
for name in (
    "variant.resolve",
    "prs.calculate_score",
    "active_genome_index.classify_genotype_support",
):
    print(name, exact[name])
print("all exact", list(map(sum, zip(*exact.values()))))
