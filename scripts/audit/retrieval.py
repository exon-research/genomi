"""Measure complete searches on synthetic public indexes. Run with PYTHONPATH=src."""

import argparse
import gc
import json
import os
import statistics
import tempfile
import time
import tracemalloc
from unittest.mock import patch

from genomi.interfaces.mcp import handle_request
from genomi.retrieval import hybrid, index


def cases(size):
    weights = {"title": 1.0}
    plain = index.public_index_path("plain")
    catalog = index.public_index_path("catalog")
    docs = [hybrid.RetrievalDocument(str(i), {"title": "shared term"}, {"id": i}) for i in range(size)]
    index.refresh_index(plain, source="plain", documents=docs, field_weights=weights, scope="public")
    for i in range(size):
        label = "common" if i < size - 3 else "scarce"
        group = "keep" if i >= size - 20 else "other"
        docs[i] = hybrid.RetrievalDocument(
            str(i), {"title": f"shared {label}"}, {"id": i, "label": label}, {"group": [group]},
        )
    index.refresh_index(catalog, source="catalog", documents=docs, field_weights=weights, scope="public")

    def search(path, term, facets=None):
        return index.search_index(
            path, queries=[hybrid.RetrievalQuery(term, "query")], required_facets=facets, limit=10,
        )

    def semantic():
        response = handle_request({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "genomi.search_indexes", "arguments": {
                "source": "catalog", "query": "common", "limit": 10,
                "semantic_context": {"raw_query": "common", "host_expansions": ["scarce", "absent"]},
            }},
        })
        return json.loads(response["result"]["content"][0]["text"])

    return {
        "all": (lambda: search(plain, "shared"), size, range(10)),
        "rare": (lambda: search(catalog, "scarce"), 3, range(size - 3, size)),
        "miss": (lambda: search(catalog, "absent"), 0, range(0)),
        "filtered": (lambda: search(catalog, "shared", {"group": ["KEEP"]}), 20, range(size - 20, size - 10)),
        "mcp": (semantic, size, range(10)),
    }


def word_cases(size):
    path = index.public_index_path("words")
    width = len(str(size))
    for name, matched in (("word_sparse", size // 100), ("word_dense", size)):
        start = size - matched
        documents = (
            hybrid.RetrievalDocument(
                str(i).zfill(width), {"title": "糖尿病" if i >= start else f"Study {i}"}, {"id": i},
            )
            for i in range(size)
        )
        index.refresh_index(path, source="words", documents=documents, field_weights={"title": 1.0}, scope="public")

        def search():
            return index.search_index(path, queries=[hybrid.RetrievalQuery("糖尿病", "query")], limit=10)

        yield name, (search, matched, range(start, min(start + 10, size)))


def check(result, matched, expected):
    if "search_results" in result:
        assert result["status"] == "completed"
        usage = result["semantic_context"]
        term, = usage["term_matches"]
        assert term["text"] == "scarce"
        assert [r["doc_id"] for r in term["matched_records"]] == [str(i) for i in range(matched - 3, matched)]
        assert [term["text"] for term in usage["term_misses"]] == ["absent"]
        page, = result["search_results"]
        assert page["retrieval"]["matched_count"] == matched
        assert [r["metadata"]["id"] for r in page["hits"]] == list(expected)
    else:
        assert result["diagnostics"]["matched_count"] == matched
        assert [hit.payload["id"] for hit in result["hits"]] == list(expected)
        assert [hit.streams[0]["rank"] for hit in result["hits"]] == list(range(1, len(expected) + 1))


def measure(run, matched, expected, samples, *, in_process):
    check(run(), matched, expected)
    durations = []
    cpu_times = []
    for _ in range(samples):
        gc.collect()
        start = time.perf_counter()
        cpu_start = time.process_time()
        result = run()
        cpu_times.append(1000 * (time.process_time() - cpu_start))
        durations.append(1000 * (time.perf_counter() - start))
        check(result, matched, expected)
    stats = {
        "matched": matched, "returned": len(expected), "samples": samples,
        "median_ms": round(statistics.median(durations), 3),
        "range_ms": [round(fn(durations), 3) for fn in (min, max)],
    }
    if in_process:
        stats["median_cpu_ms"] = round(statistics.median(cpu_times), 3)
        gc.collect()
        tracemalloc.start()
        result = run()
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        check(result, matched, expected)
        stats["peak_python_mib"] = round(peak / 2**20, 3)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=10000)
    parser.add_argument("--samples", type=int, default=7)
    args = parser.parse_args()
    if args.size < 100 or args.samples < 1 or not __debug__:
        parser.error("Use at least 100 documents and 1 sample with assertions enabled.")
    with tempfile.TemporaryDirectory() as home, patch.dict(
        os.environ, GENOMI_HOME=home, GENOMI_SESSION_ID="retrieval-audit", GENOMI_MCP_BACKGROUND="1",
    ):
        os.environ.pop("GENOMI_CONTEXT", None)
        os.environ.pop("GENOMI_SHARED_EVIDENCE_DB", None)
        for group in (cases(args.size).items(), word_cases(args.size)):
            for name, case in group:
                stats = measure(*case, args.samples, in_process=name != "mcp")
                print(json.dumps({"case": name, "size": args.size, **stats}), flush=True)
