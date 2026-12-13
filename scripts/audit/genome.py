"""Measure a single-sample public VCF, with separate build and query accounting."""

from collections import Counter
import hashlib
import json
import subprocess
import os
import resource
import statistics
import sys
import tempfile
import time
from pathlib import Path


def measure(label, func, n=5):
    times = []
    for _ in range(n):
        start = time.perf_counter()
        result = func()
        times.append(round((time.perf_counter() - start) * 1000, 3))
    print(
        json.dumps(
            dict(
                stage=label,
                first_ms=times[0],
                median_repeat_ms=statistics.median(times[1:]) if n > 1 else None,
                peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            )
        ),
        flush=True,
    )
    return result


def verify_public_input(path, build):
    # Limit this development harness to the public files documented in the audit.
    known = {
        "adb4d4a50048aa13353a06b84fcfcbca09a5d17525efaa4cea44f8822e81175c": "GRCh38",
        "5625b1c6beab22c0ba800e35dd72d2470bb75dbf4f07581f98ec10b73e174d34": "GRCh37",
    }
    with path.open("rb") as f:
        digest = hashlib.sha256()
        for chunk in iter(lambda: f.read(1048576), b""):
            digest.update(chunk)
    if known.get(digest.hexdigest()) != build:
        raise ValueError("Expected the public audit fixture and matching build")
    print(digest.hexdigest(), build, flush=True)


def run(path, build):
    import pysam

    verify_public_input(path, build)
    with tempfile.TemporaryDirectory() as index_dir:
        index = Path(index_dir) / "copy.tbi"
        measure(
            "tabix_build",
            lambda: subprocess.run(
                ["bcftools", "index", "-ft", "-o", str(index), str(path)], check=True
            ),
            1,
        )
        print(
            dict(
                indexer_peak_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
            ),
            flush=True,
        )
    # Sample across all autosomes in HG002 and the available chromosome in HG00096.
    total = int(subprocess.check_output(["bcftools", "index", "-n", str(path)]))
    print(dict(total=total), flush=True)
    stride = max(1, total // 256)
    with pysam.VariantFile(path) as vcf:
        assert len(vcf.header.samples) == 1
        targets = [(r.contig, r.pos) for i, r in enumerate(vcf) if i % stride == 0][
            :256
        ]

    def indexed():
        with pysam.VariantFile(path) as vcf:
            return [
                [
                    (r.pos, r.ref, r.alts, r.samples[0]["GT"])
                    for r in vcf.fetch(c, p - 1, p)
                    if r.pos == p
                ]
                for c, p in targets
            ]

    expected = measure("pysam_indexed", indexed)
    with tempfile.TemporaryDirectory() as tmp:
        positions = Path(tmp) / "targets.tsv"
        positions.write_text("".join(f"{c}\t{p}\n" for c, p in targets))

        def native():
            import re

            data = subprocess.check_output(
                [
                    "bcftools",
                    "query",
                    "-R",
                    str(positions),
                    "--regions-overlap",
                    "0",
                    "-f",
                    "%CHROM\t%POS\t%REF\t%ALT[\t%GT]\n",
                    str(path),
                ],
                text=True,
            )
            rows = {}
            for line in data.splitlines():
                c, p, ref, alt, gt = line.split("\t")
                rows.setdefault((c, int(p)), []).append(
                    (
                        int(p),
                        ref,
                        tuple(alt.split(",")),
                        tuple(map(int, re.split(r"[|/]", gt))),
                    )
                )
            return [rows.get(site, []) for site in targets]

        assert measure("bcftools_targets", native) == expected
    from genomi.operations import call_operation, require_params_in_input_schema
    from genomi.operations.registry.agi_access import open_agi
    from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
    from genomi.active_genome_index.observations import called_indices

    root = Path(os.environ["GENOMI_HOME"])
    measure(
        "parse_register",
        lambda: call_operation(
            "genomi.parse_source", dict(source=str(path), genome_build=build)
        ),
        1,
    )
    print(
        dict(
            source_bytes=path.stat().st_size,
            index_bytes=Path(str(path) + ".tbi").stat().st_size,
            home_bytes=sum(p.stat().st_size for p in root.rglob("*") if p.is_file()),
        ),
        flush=True,
    )

    def authorize():
        return open_agi(
            need=ActiveGenomeIndexNeed.VARIANT, action="measuring public fixture"
        )

    reader = measure("authorize_verify", authorize, 3)
    assert reader.complete

    def anchors():
        return [
            [
                (
                    r["pos"],
                    r["ref"],
                    tuple(r["alts"]),
                    tuple(called_indices(r["genotype"], r["alts"])),
                )
                for r in group
            ]
            for group in reader.query_anchors(targets)
        ]

    actual = measure("reader_anchors", anchors)
    print(
        dict(
            anchors=len(targets),
            records=sum(map(len, expected)),
            mismatched=sum(x != y for x, y in zip(expected, actual, strict=True)),
        ),
        flush=True,
    )
    assert actual == expected
    # Preserve source spelling (including repeated tags, flags and precision).
    # VariantFile serializes its parsed values, so compare raw tabix lines.
    with pysam.TabixFile(str(path)) as source:
        expected_info = [
            [
                row.split("\t")[7]
                for row in source.fetch(c, p - 1, p)
                if int(row.split("\t", 2)[1]) == p
            ]
            for c, p in targets
        ]
    observed_info = [
        [record["info_raw"] for record in group]
        for group in reader.query_anchors(targets)
    ]
    assert observed_info == expected_info
    print(dict(exact_info=sum(map(len, expected_info))), flush=True)
    # Same point and 101-base overlap questions in htslib and Genomi.
    # Include the starts and the interior of long events in each window.
    windows = targets[::16]

    def fetch_windows(vcf, width):
        return [
            sorted((r.pos, r.ref, r.alts) for r in vcf.fetch(c, p - 1, p + width))
            for c, p in windows
        ]

    def native_windows(width):
        with pysam.VariantFile(path) as vcf:
            return fetch_windows(vcf, width)

    def reader_windows(width):
        return [
            sorted(
                (r["pos"], r["ref"], tuple(r["alts"]))
                for r in reader.query_region(c, p, p + width, limit=10000)
            )
            for c, p in windows
        ]

    for width in (0, 100):
        wanted = measure(f"pysam_windows_{width + 1}", lambda: native_windows(width))
        with pysam.VariantFile(path) as vcf:
            held = measure(
                f"pysam_open_{width + 1}", lambda: fetch_windows(vcf, width)
            )
        assert held == wanted
        observed = measure(f"reader_windows_{width + 1}", lambda: reader_windows(width))
        print(
            dict(
                width=width + 1,
                windows=len(windows),
                events=sum(map(len, wanted)),
                mismatches=sum(a != b for a, b in zip(wanted, observed, strict=True)),
            ),
            flush=True,
        )
        assert observed == wanted
        grouped = measure(
            f"reader_grouped_{width + 1}",
            lambda: reader.query_regions(
                [(c, p, p + width) for c, p in windows], limit=10000
            ),
        )
        assert [
            sorted((r["pos"], r["ref"], tuple(r["alts"])) for r in rows)
            for rows in grouped
        ] == wanted
    states = measure("site_calls", lambda: reader.classify_site_calls(targets))
    print(
        dict(
            site_count=len(states),
            state_counts=dict(Counter(row["state"] for row in states)),
            state_digest=hashlib.sha256(
                json.dumps(states, sort_keys=True).encode()
            ).hexdigest(),
        ),
        flush=True,
    )
    # A deterministic additive panel, independent of disease annotations.
    panel = []
    for (c, p), rows in zip(targets, expected, strict=True):
        if len(rows) != 1:
            continue
        _, ref, alts, gt = rows[0]
        if len(alts) == 1 and len(ref) == len(alts[0]) == 1 and alts[0].isalpha():
            panel.append(
                dict(
                    chrom=c,
                    pos=p,
                    variant_index=len(panel),
                    reference_allele=ref,
                    effect_allele=alts[0],
                    other_allele=ref,
                    effect_weight=(-1) ** len(panel) * 0.125,
                )
            )

    def score_open(vcf):
        return [
            next(
                r
                for r in vcf.fetch(v["chrom"], v["pos"] - 1, v["pos"])
                if r.pos == v["pos"]
            )
            .samples[0]["GT"]
            .count(1)
            * v["effect_weight"]
            for v in panel
        ]

    def score():
        with pysam.VariantFile(path) as vcf:
            return score_open(vcf)

    contributions = measure("pysam_panel", score)
    with pysam.VariantFile(path) as vcf:
        assert measure("pysam_panel_open", lambda: score_open(vcf)) == contributions

        def overlapping_panel():
            # Only for these known single-sample, biallelic SNV targets.
            amounts = []
            for v in panel:
                rows = list(vcf.fetch(v["chrom"], v["pos"] - 1, v["pos"]))
                if len(rows) != 1 or rows[0].pos != v["pos"]:
                    amounts.append(None)
                else:
                    amounts.append(rows[0].samples[0]["GT"].count(1) * v["effect_weight"])
            return amounts

        conservative = measure("pysam_panel_overlap", overlapping_panel)
    terms = measure("reader_panel", lambda: reader.dosage_for_variants(panel))
    assert conservative == [
        row["contribution"] if row["status"] == "matched" else None for row in terms
    ]
    matched = [
        (row["contribution"], amount)
        for row, amount in zip(terms, contributions, strict=True)
        if row["status"] == "matched"
    ]
    assert matched and all(x == y for x, y in matched)
    print(
        dict(
            panel=len(panel),
            matched=len(matched),
            sum_matched=sum(x for x, y in matched),
            gaps=[t.get("reason") for t in terms if t["status"] != "matched"],
        ),
        flush=True,
    )
    probes = [
        dict(chrom=c, pos=p, ref=rows[0][1], alt=rows[0][2][0])
        for (c, p), rows in zip(targets, expected, strict=True)
        if rows and rows[0][2][0].isalpha()
    ][:6]
    name = "active_genome_index.classify_genotype_support"
    from genomi.interfaces.presentation import present_result

    def separate():
        results = []
        for params in probes:
            require_params_in_input_schema(name, params)
            results.append(present_result(name, call_operation(name, params)))
        return results

    measure("schema_setup", lambda: require_params_in_input_schema(name, probes[0]), 1)
    before = measure("six_separate", separate, 3)
    from genomi.analysis import analyze

    calls = [(name, params) for params in probes]
    after = measure("six_batched", lambda: analyze(calls), 3)
    print([row.get("support_status") for row in before], flush=True)
    assert len(before) == len(after) == 6
    for x, y in zip(before, after, strict=True):
        for key in (
            "support_status",
            "evidence_envelope",
            "sample_observation",
            "agi_snapshot_id",
            "defaults_applied",
        ):
            assert key in x and x[key] == y[key], key


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as home:
        os.environ.update(
            GENOMI_HOME=home, GENOMI_CONTEXT="", GENOMI_SESSION_ID="public-audit"
        )
        run(Path(sys.argv[1]).resolve(), sys.argv[2])
