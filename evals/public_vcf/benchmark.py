"""Run the public VCF benchmark in a fresh Genomi home per sample/build."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from checks import (
    allele,
    check_alleles,
    check_change_support,
    check_followups,
    check_marker_panel,
    check_score,
    clinvar_truth,
    sample_truth,
)
from sources import FILES, prepare, project, score_rows


class Run:
    def __init__(self):
        self.checks = {}
        self.calls = Counter()
        self.sizes = Counter()

    def check(self, key, condition):
        counts = self.checks.setdefault(key, [0, 0])
        counts[0] += int(bool(condition))
        counts[1] += 1

    def tool(self, name, **params):
        from genomi.interfaces import mcp

        payload = (
            {"name": name, "arguments": params}
            if name.startswith("genomi.")
            else {
                "name": "genomi.invoke",
                "arguments": {"tool": name, "params": params},
            }
        )
        response = mcp.handle_request(
            {"method": "tools/call", "params": payload, "id": 1}
        )["result"]
        message = response["content"][0]["text"]
        if response.get("isError"):
            raise RuntimeError(f"{name}: {message[:1800]}")
        self.calls[name] += 1
        self.sizes[name] += len(message.encode())
        return json.loads(message)


def benchmark(root, name, home):
    from genomi.active_genome_index.active_genome_index import ActiveGenomeIndexNeed
    from genomi.operations.registry.agi_access import open_agi
    from genomi.runtime import context

    sample, build = name.split("_")[:2]
    score_path = root / f"PGS000001_hmPOS_{build}.txt.gz"
    score = score_rows(score_path)
    source = home / "public.vcf.gz"
    project(root / name, "chr" if build == "GRCh38" else "", source, score)
    truth = sample_truth(source)
    run = Run()
    run.tool("genomi.describe_context")
    run.tool("genomi.parse_source", source=str(source), genome_build=build)
    run.tool("genomi.describe_context")
    qc = run.tool("active_genome_index.classify_callset_qc")
    run.check("record_count", qc["summary"]["total_records"] == len(truth))
    run.check(
        "variant_only",
        qc["input_type"] == "variant_only_callset"
        and not qc["absence_claims_allowed_by_default"],
    )
    reader = open_agi(
        need=ActiveGenomeIndexNeed.REFERENCE, action="checking public benchmark"
    )
    check_alleles(run, reader, truth, home, build)
    check_marker_panel(run, reader, build, truth)
    matched = check_score(run, build, score_path, score, truth)
    library = home / "resources" / "clinvar" / build / "clinvar.vcf.gz"
    if build == "GRCh38":
        project(root / "clinvar_20251208.vcf.gz", "", library, score)
        earlier = clinvar_truth(library, truth)
        baseline = run.tool("evidence_updates.record_finding_snapshot")
        run.check(
            "baseline",
            baseline.get("finding_snapshot", {}).get("finding_count") == len(earlier),
        )
    project(
        root / ("GRCh37/clinvar.vcf.gz" if build == "GRCh37" else "clinvar.vcf.gz"),
        "",
        library,
        score,
    )
    current = clinvar_truth(library, truth)
    changes = {}
    if build == "GRCh38":
        result = run.tool("evidence_updates.compare_finding_snapshot", limit=100)
        check_change_support(run, source, result, current)
        counts = result.get("change_counts", {})
        changes = counts
        for kind, expected_ids in {
            "newly_matched": current.keys() - earlier.keys(),
            "no_longer_matched": earlier.keys() - current.keys(),
            "reclassified": {
                k
                for k in current.keys() & earlier.keys()
                if current[k][4] != earlier[k][4]
            },
        }.items():
            run.check(
                "change_identities",
                {row["clinvar_id"] for row in result.get(kind, [])} == expected_ids,
            )
        run.check(
            "gains", counts.get("newly_matched") == len(current.keys() - earlier.keys())
        )
        run.check(
            "losses",
            counts.get("no_longer_matched") == len(earlier.keys() - current.keys()),
        )
        run.check(
            "reclassification",
            counts.get("reclassified")
            == sum(
                earlier[k][4] != current[k][4] for k in current.keys() & earlier.keys()
            ),
        )
    match = run.tool("clinvar.match_variants")
    matches = Path(context.active_agi_record()["matches"])
    observed = {}
    for line in matches.read_text().splitlines():
        record = json.loads(line)["clinvar"]
        observed[record["clinvar_id"]] = (
            *allele(record),
            record.get("clinical_significance") or ".",
            record.get("review_status") or ".",
        )
    for vid in observed.keys() | current.keys():
        run.check("clinvar_identity", observed.get(vid) == current.get(vid))
    run.check("clinvar_count", match["stats"]["written_records"] == len(current))
    check_followups(run, current)
    scan = run.tool("clinvar.scan_candidates")
    review = run.tool("health_markers.review_genome")
    for panel in [scan, review["clinvar"]]:
        run.check("scan_count", panel["summary"]["total_match_records"] == len(current))
    for marker in review["marker_calls"]:
        chrom, pos = marker["position"].split(":")
        row = truth.get((chrom, int(pos)))
        if row:
            run.check(
                "marker_dosage",
                marker.get("effect_allele_copies")
                == row[3].count(marker["effect_allele"]),
            )
        else:
            run.check(
                "unrepresented_marker", marker.get("effect_allele_copies") is None
            )
    secondary = run.tool("rare_variants.screen_secondary_findings")
    run.check(
        "screen_scope",
        len({gene["gene"] for gene in secondary["genes"]})
        == secondary["secondary_findings_list"]["gene_count"]
        > 0
        and secondary["evidence_envelope"]["coverage"]["genome_source_scope"]
        == "variant_sites_only",
    )
    for gene in secondary["genes"]:
        run.check(
            "screen_accounting",
            gene["listed_clinvar_variant_count"]
            == gene["assessed_variant_count"] + gene["not_assessed_variant_count"],
        )
    triage = run.tool("rare_variants.triage_candidates")
    for item in triage["candidates"]:
        c, p, r, a = allele(item["variant"])
        run.check("triage_carried", truth[c, p][0] == r and a in truth[c, p][3])
    return dict(
        sample=sample,
        build=build,
        changes=changes,
        rows=len(truth),
        clinvar=len(current),
        pgs_overlap=matched,
        checks=run.checks,
        calls=run.calls,
        bytes=run.sizes,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--case", help="Example: HG002_GRCh38")
    args = parser.parse_args()
    root = args.data.resolve()
    cases = [
        name
        for name in FILES
        if name.startswith(args.case or "HG") and name.endswith("_benchmark.vcf.gz")
    ]
    if not cases:
        parser.error("No matching public callset")
    prepare(root, args.fetch)
    failed = False
    for name in cases:
        with (
            tempfile.TemporaryDirectory(prefix="genomi-benchmark-") as tmp,
            patch.dict(
                os.environ,
                GENOMI_HOME=tmp,
                GENOMI_CONTEXT="",
                GENOMI_SESSION_ID="public-vcf-benchmark",
                GENOMI_MCP_BACKGROUND="0",
            ),
        ):
            result = benchmark(root, name, Path(tmp))
            print(json.dumps(result, sort_keys=True), flush=True)
            failed |= any(p != n for p, n in result["checks"].values())
    raise SystemExit(int(failed))


if __name__ == "__main__":
    main()
