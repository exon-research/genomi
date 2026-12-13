"""Local, synthetic source tasks with narrow independent Python oracles."""

import json
import os
import statistics
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path


def size(value):
    return len(json.dumps(value, separators=(",", ":")).encode())


def measure(label, operation, n=21):
    durations = []
    for _ in range(n):
        start = time.perf_counter_ns()
        result = operation()
        durations.append((time.perf_counter_ns() - start) / 1e6)
    print(
        label,
        "first_ms",
        round(durations[0], 4),
        "median_ms",
        round(statistics.median(durations[1:]), 4),
        "bytes",
        size(result),
    )
    return result


def compare(root):
    from Bio.Seq import Seq
    from genomi.analysis import analyze
    from genomi.interfaces.mcp import handle_request
    from genomi.operations import require_params_in_input_schema
    from tests.test_publication_inspection import article, xml

    def call(name, **params):
        require_params_in_input_schema(name, params)
        return measure(name, lambda: analyze([(name, params)])[0])

    sequence = "ATGGCCGACTAA"
    expected = measure("Bio.Seq", lambda: str(Seq(sequence).translate()))
    result = call("sequence.translate", sequence=sequence)
    assert result["translation"]["amino_acids"] == expected

    bed = root / "sites.bed"
    bed.write_text("".join(f"chr3\t{i}\t{i + 1}\tx{i}\n" for i in range(10000)))

    def point():
        return sum(
            c == "chr3" and int(start) < 1250 <= int(end)
            for c, start, end, _ in (
                line.split() for line in bed.read_text().splitlines()
            )
        )

    count = measure("BED", point)
    result = call(
        "region.retrieve_features",
        region="chr3:1250",
        assembly="GRCh38",
        encode_ccre_bed=str(bed),
    )
    assert sum(r["overlap_bp"] for r in result["features"]) == count == 1

    doc = root / "records.xml"
    doc.write_text(
        xml(
            article(
                9,
                "A <i>field</i> survey",
                links='<CommentsCorrections RefType="RetractionIn"><PMID>10</PMID></CommentsCorrections>',
            )
        )
    )

    def notice():
        record = ET.parse(doc).find(".//MedlineCitation")
        link = record.find(".//CommentsCorrections")
        return (
            "".join(record.find("Article/ArticleTitle").itertext()),
            link.get("RefType"),
            link.findtext("PMID"),
        )

    expected = measure("ElementTree", notice)
    (record,) = call("research.inspect_publications", export=str(doc))["publications"]
    (link,) = record["linked_records"]
    assert (record["title"], link["relation"], link["pmid"]) == expected

    args = {"tool": "health_markers.list_domains", "params": {}}
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "genomi.invoke", "arguments": args},
    }
    print("MCP request bytes", size(request))

    def dispatch():
        reply = handle_request(request, transport="stdio")["result"]
        assert not reply.get("isError")
        return json.loads(reply["content"][0]["text"])

    os.environ["GENOMI_MCP_BACKGROUND"] = "0"
    inline = measure("inline", dispatch)
    os.environ["GENOMI_MCP_BACKGROUND"] = "1"
    assert measure("worker", dispatch, 6) == inline


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(
            HOME=tmp, GENOMI_HOME=tmp, GENOMI_CONTEXT="", GENOMI_SESSION_ID="synthetic"
        )
        compare(Path(tmp))
