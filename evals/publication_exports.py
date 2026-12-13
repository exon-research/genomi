"""Compare two independently exported publication sets through the presented MCP contract."""

import argparse
import hashlib
import json
from pathlib import Path

from genomi.interfaces.mcp import handle_request

OPERATION = "research.inspect_publications"


def inspect(path, **options):
    response = handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": OPERATION,
                "arguments": {"export": str(path), **options},
            },
        }
    )
    result = response["result"]
    text = result["content"][0]["text"]
    data = json.loads(text)
    if result.get("isError") or data.get("coverage_state") != "data_returned":
        raise ValueError("No comparable publication data")
    if "next_offset" in data:
        raise ValueError("Use at most five records for this small cross-source check")
    if data["evidence_envelope"]["negative_inference"]["allowed"]:
        raise ValueError("Unexpected negative inference")
    return data, len(text.encode())


def snapshot(path):
    metadata, preview = inspect(path)
    record, expanded = inspect(path, include_abstracts=True)
    coverage = record["evidence_envelope"]["coverage"]
    raw = path.read_bytes()
    if (
        coverage != metadata["evidence_envelope"]["coverage"]
        or hashlib.sha256(raw).hexdigest() != coverage["sha256"]
    ):
        raise ValueError("Export changed")
    papers = {}
    for index, (short, full) in enumerate(
        zip(metadata["publications"], record["publications"], strict=True), 1
    ):
        pmid = full["pmid"]
        if pmid in papers or index != full["record_number"]:
            raise ValueError("Ambiguous paper identity")
        sections = full.pop("abstract_sections", [])
        if full != short or len(sections) != full["abstract_section_count"]:
            raise ValueError("Citation changed on expansion")
        papers[pmid] = {
            "doi": full["doi"].lower(),
            "text": [" ".join(section["text"].split()) for section in sections],
            "links": sorted(
                (link["relation"].lower().replace(" ", ""), link["pmid"])
                for link in full.get("linked_records", [])
                if "pmid" in link
            ),
        }
    return papers, {
        "format": coverage["format"],
        "sha256": coverage["sha256"],
        "bytes": len(raw),
        "citation_bytes": preview,
        "with_abstracts_bytes": expanded,
        "linked_records": sum(
            len(p.get("linked_records", [])) for p in metadata["publications"]
        ),
    }


def compare(xml, core):
    a, pubmed = snapshot(xml)
    b, europe = snapshot(core)
    if pubmed["format"] != "pubmed_xml" or europe["format"] != "europe_pmc_json":
        raise ValueError("Use one PubMed article set and one Europe PMC core export")
    if a.keys() != b.keys():
        raise ValueError("Different sets of publication identities")
    differences = {
        field: sum(a[key][field] != b[key][field] for key in a)
        for field in ("doi", "text", "links")
    }
    return {
        "sources": [pubmed, europe],
        "papers": len(a),
        "abstract_sections": [
            sum(len(r["text"]) for r in group.values()) for group in (a, b)
        ],
        "differences_by_paper": differences,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", type=Path)
    parser.add_argument("core", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.xml, args.core), indent=2))
