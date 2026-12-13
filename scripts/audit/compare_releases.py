"""Run from the checkout with PYTHONPATH=src python -m scripts.audit.compare_releases.

Compare counts on the two tiny, synthetic biallelic ClinVar fixtures only.
Timings exclude imports, fixture installation and filesystem cache eviction.
The plain Python baseline retains a dictionary in memory. Genomi also persists
a snapshot and returns individual changes with sample evidence. Neither timings
nor output sizes here estimate costs for a production genome.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch


def rows(path):
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            yield line.split("\t")


def called_sites(path):
    return {
        (row[0], row[1], row[3], row[4])
        for row in rows(path)
        if row[6] == "PASS" and "1" in row[9].split(":")[0].split("/")
    }


def classifications(path, sites):
    result = {}
    for chrom, pos, vid, ref, alt, _, _, info in rows(path):
        if (chrom, pos, ref, alt) in sites:
            fields = dict(entry.split("=", 1) for entry in info.split(";"))
            result[vid] = (
                fields["CLNSIG"].replace("Conflicting_interpretations", "Conflicting_classifications"),
                fields["CLNREVSTAT"], fields["CLNDN"], fields["GENEINFO"],
            )
    return result


def compare(previous, current):
    counts = {
        "newly_matched": len(current.keys() - previous.keys()),
        "no_longer_matched": len(previous.keys() - current.keys()),
        "reclassified": 0,
        "review_status_changed": 0,
        "context_changed": 0,
        "unchanged": 0,
    }
    for key in current.keys() & previous.keys():
        old, new = previous[key], current[key]
        if old[0] != new[0]:
            counts["reclassified"] += 1
        elif old[1] != new[1]:
            counts["review_status_changed"] += 1
        elif old[2:] != new[2:]:
            counts["context_changed"] += 1
        else:
            counts["unchanged"] += 1
    return counts


def timed(task, repeats=1):
    elapsed = []
    for _ in range(repeats):
        start = perf_counter_ns()
        result = task()
        elapsed.append(perf_counter_ns() - start)
    return result, median(elapsed) / 1e6


def json_bytes(data):
    return len(json.dumps(data, separators=(",", ":")).encode())


def run():
    from genomi.interfaces.presentation import present_result
    from genomi.operations import call_operation
    from tests import test_evidence_updates as fx

    sites, plain_parse = timed(lambda: called_sites(fx.GENOME))
    earlier, plain_record = timed(lambda: classifications(fx.EARLIER_RELEASE, sites))

    def direct():
        return compare(earlier, classifications(fx.LATER_RELEASE, sites))

    expected, plain_first = timed(direct)
    _, plain_repeat = timed(direct, 10)

    fixture = fx.EvidenceUpdateTestCase()
    try:
        fixture.setUp()
        fixture.install_earlier_release()
        _, parse = timed(lambda: fixture.parse(fx.GENOME))
        _, record = timed(lambda: call_operation(fx.RECORD, {}))
        fixture.install_later_release()
        changed, first = timed(lambda: call_operation(fx.COMPARE, {}))
        again, repeat = timed(lambda: call_operation(fx.COMPARE, {}), 10)
        if changed["change_counts"] != expected or again["change_counts"] != expected:
            raise AssertionError("Genomi and independent VCF counts disagree")
        # Holding the release label fixed while replacing its contents is
        # invisible to a counts-only diff. A release-aware comparison must stop.
        fixture.install_clinvar_release(
            fx.LATER_RELEASE.read_text().replace("2026-02-02", "2026-01-05"),
            retrieved_at=fx.LATER_RETRIEVED_AT,
        )
        conflict = call_operation(fx.COMPARE, {})
        reason = conflict["evidence_envelope"]["observations"]["reason"]
        if reason != "release_content_mismatch":
            raise AssertionError(conflict["status"])
        return {
            "change_counts": expected,
            "same_release_different_contents": reason,
            "genomi_ms": dict(parse=parse, record=record, first_compare=first, median_10_repeats=repeat),
            "python_ms": dict(parse=plain_parse, record=plain_record, first_compare=plain_first, median_10_repeats=plain_repeat),
            "genomi_report_bytes": json_bytes(present_result(fx.COMPARE, changed)),
            "counts_only_bytes": json_bytes(expected),
        }
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    with TemporaryDirectory() as home, patch.dict(
        os.environ, HOME=home, XDG_DATA_HOME=home, GENOMI_HOME=str(Path(home) / "genomi")
    ):
        print(json.dumps(run(), indent=2))
